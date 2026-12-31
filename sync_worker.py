"""Run due merchant batches through a locally installed authorized adapter."""
from contextlib import closing
from datetime import date, datetime, timedelta
import importlib.util
import logging
import os
import time
from zoneinfo import ZoneInfo

from jl_capture import attach_capture_store
from jl_sync import AuthorizationRequired, enqueue, run_batch
from storage import DB, ROOT, db, process_lock


def adapter_configured():
    return importlib.util.find_spec('jl_source') is not None


def sync_once():
    manual = os.environ.get('JL_MANUAL_SYNC') == '1'
    if manual:
        from jialian_inventory_sync import sync_once as sync_inventory_once
        sync_inventory_once(os.environ.get('JL_MANUAL_RUN_ID') or None)
        return
    if not DB.is_file() or (not manual and not (ROOT / 'data' / 'jl-sync-enabled').is_file()):
        return
    # 交易统计统一使用分润明细表；不再运行旧的交易流水采集器。
    with process_lock('sync', wait=True), closing(db()) as connection:
        attach_capture_store(connection, DB.with_name('jialian_capture.sqlite'))
        first_day = date.fromisoformat(connection.execute(
            "SELECT v FROM config WHERE k='sync_first_day'"
        ).fetchone()[0])
        now = datetime.now(ZoneInfo('Asia/Shanghai'))
        target_day = now.date() - timedelta(days=1 if now.hour >= 3 else 2)
        periods = []
        requested_period = os.environ.get('JL_RETRY_PERIOD', '').strip()
        if requested_period:
            try:
                requested_day = date.fromisoformat(requested_period)
            except ValueError:
                logging.error('Invalid manual retry period: %r', requested_period)
                return
            if requested_day < first_day or requested_day > now.date():
                logging.error('Manual retry period is outside the configured range: %s', requested_period)
                return
            enqueue(connection, requested_day)
            periods = [row[0] for row in connection.execute(
                "SELECT period FROM jl_batch WHERE period=? AND period<>'full'", (requested_period,)
            )]
        elif target_day >= first_day:
            # Automatic runs are deliberately T-1 only; never enqueue/backfill
            # the historical interval from sync_first_day.
            enqueue(connection, target_day)
            target = target_day.isoformat()
            periods = [row[0] for row in connection.execute("""
                SELECT period FROM jl_batch b
                WHERE period=? AND COALESCE(b.error,'') NOT IN ('等待授权会话','需要登录') AND (
                    (listed=0 AND attempts<3)
                    OR EXISTS (SELECT 1 FROM jl_task t WHERE t.period=b.period
                               AND t.status<>'done' AND t.attempts<3)
                )
            """, (target,))]
        if not periods:
            return
        source = None
        try:
            if not adapter_configured():
                raise AuthorizationRequired
            # 使用与人工页面相同的 v2 采集流程：按日期控件提交后以可见
            # 列表行读取结果，避免旧版分页文本导致“有数据却判空”。
            from jl_source_v2 import JiaLianSource
            source = JiaLianSource()
            from jl_import import apply_verified_merchants
            if not source.check_session():
                raise AuthorizationRequired
            for period in periods:
                # Limit work per invocation. The next scheduled run resumes at the saved cursor.
                for _ in range(100):
                    try:
                        run_batch(connection, period, source, capture=True)
                        with connection:
                            apply_verified_merchants(connection)
                    except AuthorizationRequired:
                        raise
                    except Exception:
                        logging.exception('Merchant batch %s failed. See batch status.', period)
                        break
                    state = connection.execute(
                        'SELECT listed FROM jl_batch WHERE period=?', (period,)
                    ).fetchone()
                    if state['listed']:
                        with connection:
                            connection.execute('UPDATE jl_batch SET error=NULL WHERE period=?', (period,))
                        break
        except AuthorizationRequired:
            with connection:
                connection.executemany(
                    "UPDATE jl_batch SET error='等待授权会话' WHERE period=?",
                    [(period,) for period in periods],
                )
            logging.info('Waiting for an authorized merchant session.')
        finally:
            if source is not None:
                # End every invocation with Chrome closed. Authorization-wait batches
                # are excluded above until a user retries them from the app.
                source.close(close_browser=True)


if __name__ == '__main__':
    if DB.is_file():
        # The business schedule is defined in Beijing time; keep worker logs
        # in the same timezone so a 03:00 T-1 run is directly searchable.
        logging.Formatter.converter = lambda *args: datetime.now(
            ZoneInfo('Asia/Shanghai')
        ).timetuple()
        logging.basicConfig(filename=ROOT / 'logs' / 'sync.log', encoding='utf-8',
                            level=logging.INFO, format='%(asctime)s Asia/Shanghai %(levelname)s %(message)s')
        try:
            sync_once()
        except Exception:
            logging.error('Merchant sync failed. Check batch status and adapter configuration.')
            raise SystemExit(1)
