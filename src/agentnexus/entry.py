"""Komut satırı girişi.

Hook çağrıları (`agentnexus hook …`) tam ayrıştırıcıyı ve kurulum/sağlayıcı
modüllerini yüklemeden doğrudan `agentnexus.hooks`a gider: Claude Code bunları her
korunan araç çağrısında ayrı bir süreç olarak başlatır.
"""

from __future__ import annotations

import sys
from typing import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["hook"] and len(args) > 1 and not args[1].startswith("-"):
        from agentnexus.hooks import run
        return run(args[1:])
    from agentnexus.cli import main as full_main
    return full_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
