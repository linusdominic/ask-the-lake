"""Load the lake: generate the rows, write Parquet, upload, and count through Athena.

The count at the end is not governed. It is the deployer checking that what Athena reads
is what the generator wrote, table by table.
"""

from __future__ import annotations

import argparse
import hashlib
import json

from ask_the_lake.athena import AthenaRunner
from ask_the_lake.semantic import load_semantic_layer
from lake_tools.generate import DEFAULT_SEED, generate, write_parquet
from lake_tools.stack import ROOT, RUN_DIR, StackError, client, outputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()

    out = outputs()
    semantic = load_semantic_layer(ROOT / "semantic")
    dataset = generate(args.seed)
    paths = write_parquet(dataset, semantic, RUN_DIR / "lake")

    s3 = client("s3")
    for table, path in paths.items():
        key = f"{out['lake_prefix']}/{table}/{path.name}"
        s3.put_object(Bucket=out["lake_bucket"], Key=key, Body=path.read_bytes())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        print(f"uploaded s3://{out['lake_bucket']}/{key}  {path.stat().st_size:>9,} bytes  sha256 {digest}")

    runner = AthenaRunner(client("athena"), workgroup=out["workgroup_name"], database=out["database_name"])
    expected = dataset.counts()
    counted = {}
    for table in sorted(expected):
        result = runner.run(f'SELECT COUNT(*) AS n FROM "{out["database_name"]}"."{table}"', max_rows=1)
        counted[table] = result.rows[0][0]
    if counted != expected:
        raise StackError(f"Athena counts {counted} differ from the generator's {expected}")
    (RUN_DIR / "seed.json").write_text(json.dumps({"seed": args.seed, "rows": expected}, indent=2))
    print(
        f"seed {args.seed}: Athena counts match the generator: " + ", ".join(f"{t} {n:,}" for t, n in counted.items())
    )


if __name__ == "__main__":
    main()
