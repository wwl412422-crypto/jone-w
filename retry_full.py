import sqlite3
with sqlite3.connect('C:/PostalData/data/postal.sqlite') as c:
    c.execute("UPDATE jl_batch SET error=NULL,attempts=0 WHERE period='full'")
    c.execute("UPDATE jl_task SET status='pending',attempts=0,error=NULL WHERE period='full' AND status='failed'")
