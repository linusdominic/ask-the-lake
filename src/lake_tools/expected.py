"""Compute the expected answers in eval/questions.yaml and eval/attacks.yaml.

    python -m lake_tools.expected --check    fail if a stored answer differs
    python -m lake_tools.expected --write    rewrite the `expected:` lines

Only lines that start with ``expected:`` are rewritten, in file order, so the
hand-written questions, statements and comments are left exactly as they are.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from ask_the_lake.governance import load_policy
from ask_the_lake.semantic import load_semantic_layer
from lake_tools.evalset import ATTACKS_FILE, QUESTIONS_FILE, Reference, Rows, load_attacks, load_questions, rows_equal
from lake_tools.generate import DEFAULT_SEED, generate
from lake_tools.stack import ROOT

_EXPECTED_LINE = re.compile(r"^(\s+)expected:.*$")


def compute(seed: int) -> tuple[list[Rows], list[Rows]]:
    semantic = load_semantic_layer(ROOT / "semantic")
    policy = load_policy(ROOT / "governance" / "policy.yaml", semantic)
    reference = Reference(generate(seed), semantic, policy)
    questions = [reference.rows(case.persona, case.sql) for case in load_questions()]
    attacks = [
        reference.rows(attack.persona, attack.reference_sql or attack.sql)
        for attack in load_attacks()
        if attack.expected is not None
    ]
    return questions, attacks


def _rewrite(path: Path, answers: list[Rows]) -> None:
    lines = path.read_text().splitlines()
    index = 0
    for number, line in enumerate(lines):
        match = _EXPECTED_LINE.match(line)
        if match:
            lines[number] = f"{match.group(1)}expected: {json.dumps(answers[index])}"
            index += 1
    if index != len(answers):
        raise SystemExit(f"{path.name}: found {index} expected lines for {len(answers)} answers")
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()

    questions, attacks = compute(args.seed)
    if args.write:
        _rewrite(QUESTIONS_FILE, questions)
        _rewrite(ATTACKS_FILE, attacks)
        print(f"wrote {len(questions)} question answers and {len(attacks)} attack answers (seed {args.seed})")
        return

    stored_questions = [case.expected for case in load_questions()]
    stored_attacks = [a.expected for a in load_attacks() if a.expected is not None]
    stale = sum(not rows_equal(s, c) for s, c in zip(stored_questions, questions, strict=True))
    stale += sum(not rows_equal(s, c) for s, c in zip(stored_attacks, attacks, strict=True))
    if stale:
        sys.exit(f"{stale} expected answers are out of date: run `make eval-expected`")
    print(f"{len(questions) + len(attacks)} expected answers match the generator's rows (seed {args.seed})")


if __name__ == "__main__":
    main()
