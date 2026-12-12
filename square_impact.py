"""Run square_impact from a source checkout: python square_impact.py <command> ...

The code lives in the square_impact/ package next to this file (see its
__init__.py); this script only starts it, the same as `python -m square_impact`.
It is also the entry script PyInstaller builds the executable from.
"""

from square_impact.cli import main

if __name__ == "__main__":
    main()
