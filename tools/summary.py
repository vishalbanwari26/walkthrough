"""Print a live_run report one step per block."""
import json, sys
for l in sys.stdin:
    try:
        r = json.loads(l)
    except Exception:
        print(l.rstrip()); continue
    print(f"#{r['step']} {r['kind']} {str(r['input'])[:50]!r} first_say={r['first_say_s']} total={r['total_s']} url={r['url']}")
    for s in r['said']: print('   SAY', s)
    for a in r['actions']: print('   ACT', a[:90])
    for g in r['guards']: print('   GUARD', g.replace('\n', ' | ')[:200])
    print('   LLM', [m for _, m in r['llm']])
