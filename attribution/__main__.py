"""CLI.

  python -m attribution synth incidents.csv        # write synthetic incidents
  python -m attribution report incidents.csv       # print the Markdown quarterly report
"""
import sys

from . import pipeline, report, synthetic


def main(argv):
    if len(argv) != 2 or argv[0] not in ("synth", "report"):
        print(__doc__)
        return 2
    if argv[0] == "synth":
        synthetic.write_csv(synthetic.generate(), argv[1])
        print(f"wrote {argv[1]}")
    else:
        print(report.build(pipeline.load(argv[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
