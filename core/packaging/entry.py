"""Start-up file of the packaged core (app-core.exe). The same as ``python -m app``."""

import multiprocessing

from app.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # otherwise a library that starts a worker would start the whole app again
    raise SystemExit(main())
