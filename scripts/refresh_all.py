#!/usr/bin/env python3
"""One-command entry point for the existing commissioner refresh pipeline."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.weekly_commissioner_refresh import smart_main

if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--official-scoring-observe':
        from dataclasses import asdict
        import json
        from fantrax.live.scoring_lifecycle import observe_official_scores

        observed = observe_official_scores(Path(sys.argv[2]), "2627", int(sys.argv[3]))
        print(json.dumps(asdict(observed), default=str))
        raise SystemExit(0 if observed.reconciled else 2)
    if len(sys.argv) == 3 and sys.argv[1] == '--official-scoring-plan':
        from dataclasses import asdict
        from datetime import datetime, timezone
        import json
        from fantrax.live.scoring_lifecycle import plan_from_receipt

        receipt = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        print(json.dumps(asdict(plan_from_receipt(receipt, datetime.now(timezone.utc))), default=str))
        raise SystemExit(0)
    raise SystemExit(smart_main())
