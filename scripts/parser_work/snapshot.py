"""Hash parser output for every source article. usage: snapshot.py SRC_DIR OUT.tsv"""
import sys, json, hashlib
src, out = sys.argv[1], sys.argv[2]
sys.path.insert(0, "scripts"); sys.path.insert(0, src)
from pathlib import Path
import dictapp.dsl_parser as p
from dictapp.reverse_article import parse_reverse_article
assert str(Path(p.__file__).resolve()).startswith(str(Path(src).resolve())), p.__file__
from dictionary_sources import iter_source_articles
def h(v): return "-" if v is None else hashlib.md5(json.dumps(v, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
n = 0
with open(out, "w", encoding="utf-8") as f:
    for a in iter_source_articles(Path("data")):
        strict = h(p.parse_dsl_article(a.body))
        rev = "-"
        if a.source == "dabruks.dsl":
            rev = ",".join(h(parse_reverse_article(x, a.body)) for x in a.heads)
        f.write(f"{a.source}\t{a.ordinal}\t{strict}\t{rev}\n")
        n += 1
        if n % 200000 == 0: print(n, flush=True)
print("done", n, flush=True)
