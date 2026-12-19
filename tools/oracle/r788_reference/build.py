import sqlite3, sys, re, datetime, shutil, hashlib, os
exec(open("/tmp/biochk/decide.py").read())
shutil.copy("/tmp/actor/actor_ko_master.db", "/tmp/biochk/final_master.db")
d = sqlite3.connect("/tmp/biochk/final_master.db")
bios = dict(r.execute("select tmdb_id, ko from bio where model='translategemma:12b' and ok=1"))
with d:
    for pid, ko, bio in d.execute("select tmdb_id, korean_name, korean_biography from actors").fetchall():
        new_name = decide[pid][1]; nb = bios.get(pid); b = nb if nb is not None else bio
        if new_name != ko:
            if b and ko: b = b.replace(ko, new_name)
            d.execute("INSERT OR IGNORE INTO actor_alias(tmdb_id,alias,alias_normalized,alias_compact,source) VALUES(?,?,?,?,?)",
                      (pid, new_name, new_name.lower().strip(), re.sub(r"\s+", "", new_name.lower()), "name_fix_r788"))
        if nb is not None or new_name != ko:
            d.execute("UPDATE actors SET korean_name=?, korean_biography=?, biography_source=CASE WHEN ? THEN 'tmdb_en_translategemma12b' ELSE biography_source END WHERE tmdb_id=?",
                      (new_name, b, 1 if nb is not None else 0, pid))
    for k, v in (("alias_rows", d.execute("select count(*) from actor_alias").fetchone()[0]), ("name_fix_version", "R788"),
                 ("bio_translate_version", "R788 translategemma:12b"), ("built_at_utc", datetime.datetime.now(datetime.timezone.utc).isoformat())):
        d.execute("INSERT OR REPLACE INTO actor_master_meta VALUES(?,?)", (k, str(v)))
d.close()
sys.path.insert(0, "/home/claude/kodiskin/tools/nas/actor_docker"); sys.dont_write_bytecode = True
import update as u
u.add_indexes("/tmp/biochk/final_master.db")
d = sqlite3.connect("/tmp/biochk/final_master.db"); d.execute("VACUUM"); 
print("integrity", d.execute("pragma integrity_check").fetchone()[0], "actors", d.execute("select count(*) from actors").fetchone()[0])
for p in (11119 if False else 0,): pass
for name in ("Wang Xuexi", "Shen Wei", "Luo Mi"):
    print(d.execute("select original_name, korean_name from actors where original_name=?", (name,)).fetchall())
d.close()
print("size", os.path.getsize("/tmp/biochk/final_master.db"), hashlib.sha256(open("/tmp/biochk/final_master.db","rb").read()).hexdigest())
