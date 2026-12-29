from contextlib import closing
from jl_source import JiaLianSource
from jl_sync import retry, run_batch
from jl_capture import attach_capture_store
from jl_import import apply_verified_merchants
from storage import DB, db, process_lock

with process_lock('sync'), closing(db()) as connection:
    attach_capture_store(connection, DB.with_name('jialian_capture.sqlite'))
    retry(connection, 'full')
    source = JiaLianSource(headless=False)
    try:
        if not source.check_session():
            raise RuntimeError('未检测到嘉联授权会话')
        source.prepared_period = 'full'
        run_batch(connection, 'full', source, capture=True)
        with connection:
            apply_verified_merchants(connection)
    finally:
        source.close()
