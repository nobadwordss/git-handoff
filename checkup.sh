#!/bin/sh
# Run checkup from this checkout without installing it.
here=$(dirname "$(readlink -f "$0")")
exec /usr/bin/python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from checkup.__main__ import main; sys.exit(main())' "$here" "$@"
