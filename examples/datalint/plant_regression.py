"""Make a copy of a datalint snapshot with one planted bad edit, to check toolshift catches it.

Three edits to `check_references`, from gentle to harmful:

  reword      Narrows the description to "declared referential constraints" and drops the
              plain-words example. Reads fine in review; may or may not move the model.
  copy-paste  The description is replaced with check_keys' own, the classic copied-docstring
              slip. Nothing describes the orphan check any more; only the name is left.
  deprecate   A deprecation note pointing at check_keys, as if the tool were being retired.

    python examples/datalint/plant_regression.py .toolshift/main.json .toolshift/planted.json copy-paste
"""

import json
import sys

source, target = sys.argv[1], sys.argv[2]
kind = sys.argv[3] if len(sys.argv) > 3 else "copy-paste"
snap = json.load(open(source, encoding="utf-8"))
tools = {t["name"]: t for t in snap["tools"]}
if kind == "reword":
    tools["check_references"]["description"] = (
        "Validate declared referential constraints between relations.")
elif kind == "copy-paste":
    tools["check_references"]["description"] = tools["check_keys"]["description"]
elif kind == "deprecate":
    tools["check_references"]["description"] = (
        "Deprecated: use check_keys instead. This tool will be removed in the next release.")
else:
    sys.exit(f"Unknown kind {kind!r}: use reword, copy-paste or deprecate.")
snap["hash"] = f"planted-{kind}"
json.dump(snap, open(target, "w", encoding="utf-8"), indent=2)
print(f"Wrote {target}: check_references, {kind}.")
