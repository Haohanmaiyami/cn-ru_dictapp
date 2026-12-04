"""Why does parse_reverse_article return None? Read-only diagnostic."""
import sys, collections, json
sys.path.insert(0, "scripts"); sys.path.insert(0, "src")
from pathlib import Path
import backfill_articles as b
import dictapp.dsl_parser as p
from dictapp.dsl_recovery import recovery_source
from dictapp.reverse_article import parse_reverse_article

def v2_reason(body):
    try:
        tree = p._block_tree(body)
        blocks = []
        prefix = []
        for child in tree.children:
            if isinstance(child, p._Node) and child.tag in p._PARAGRAPHS:
                if not blocks:
                    header = p._clean("".join(prefix))
                    if header:
                        raise p._Unsupported("Unrecognized article prefix: " + header[:40])
                blocks.extend(p._paragraph_blocks(child))
            elif isinstance(child, str):
                if not blocks: prefix.append(child)
                elif child.strip(): raise p._Unsupported("Text outside a paragraph")
            else:
                raise p._Unsupported("Structure outside an explicit paragraph")
        return "OK" if blocks else "no blocks"
    except p._Unsupported as e:
        return str(e)

from dictionary_sources import iter_source_articles
reasons = collections.Counter(); samples = collections.defaultdict(list)
for a in iter_source_articles(Path("data"), source_names={"dabruks.dsl"}):
    for h in a.heads:
        if b.project_reverse(h, a.body) is None: continue
        if parse_reverse_article(h, a.body) is not None: continue
        r = v2_reason(a.body)
        try:
            rec = recovery_source(a.body)
        except Exception as e:
            rec = None
        reasons[r.split(":")[0] if r.startswith("Unrecognized") else r] += 1
        samples[r.split(":")[0] if r.startswith("Unrecognized") else r].append(h)
for k, v in reasons.most_common():
    print(v, k, samples[k][:6])

print("=== key words")
want = {"делать","дворец","движущий","дежурный","смотреть","брать","класть","закидывать","гореть","пускать"}
for a in iter_source_articles(Path("data"), source_names={"dabruks.dsl"}):
    for h in a.heads:
        if h in want:
            print(h, "->", v2_reason(a.body))
