"""Print the two fuzz campaigns side by side: python summary.py"""
import json, os
T = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "traces")
for cfg, label in (("designed", "as designed (monitor prio 30)"), ("fixed", "Leash's fix (monitor prio 46)")):
    r = json.load(open(os.path.join(T, f"fuzz-{cfg}.json")))
    w = max(r, key=lambda x: x["monitor"]["ai_ns"])
    print(f"{label:<32} {len(r)} attacks | most the AI took of one monitor window: {w['monitor']['ai_ns'] / 1e3:>6,.0f} us"
          f" | proof {'BROKEN' if any(x['monitor']['broken'] for x in r) else 'held'}")
