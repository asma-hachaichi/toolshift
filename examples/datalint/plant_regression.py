"""Make a copy of a datalint snapshot with one realistic bad edit, to check toolshift catches it.

The edit narrows `check_references` to "declared referential constraints" and drops the
plain-words example, the kind of rewording that reads fine in review but hides the tool from
someone asking "do all my orders belong to real customers?".

    python examples/datalint/plant_regression.py .toolshift/main.json .toolshift/planted.json
"""

import json
import sys

source, target = sys.argv[1], sys.argv[2]
snap = json.load(open(source, encoding="utf-8"))
tool = next(t for t in snap["tools"] if t["name"] == "check_references")
tool["description"] = "Validate declared referential constraints between relations."
snap["hash"] = "planted"
json.dump(snap, open(target, "w", encoding="utf-8"), indent=2)
print(f"Wrote {target}: check_references description reworded.")
