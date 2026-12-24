from __future__ import annotations

from CrysDiS_startup import initialize, stage
initialize()
stage("Linux launcher: before multiprocessing worker dispatch")
import multiprocessing
multiprocessing.freeze_support()

import os
from pathlib import Path
import runpy
import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["--startup-error"]:
        from CrysDiS_startup import recovery_dialog
        recovery_dialog(sys.argv[2])
    elif sys.argv[1:2] == ["--abtem-worker"]:
        from CrysDiS_abtem_backend import worker_main
        worker_main(sys.argv[2])
    elif sys.argv[1:2] == ["--batch-worker"]:
        from CrysDiS_batch import worker_main
        from CrysDiS_startup import ready
        ready("Batch worker ready")
        raise SystemExit(worker_main(sys.argv[2]))
    elif sys.argv[1:2] == ["--batch"]:
        from CrysDiS_batch import main
        from CrysDiS_startup import ready
        ready("Batch runner ready")
        raise SystemExit(main(sys.argv[2:]))
    elif sys.argv[1:2] == ["--verify-bundle"]:
        directory = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        runpy.run_path(str(directory / "scripts/check_bundle_runtime.py"), run_name="__main__")
    else:
        os.environ.setdefault("CRYSDIS_NATIVE", "0")
        stage("Importing application")
        from CrysDiS import main
        try:
            main()
        except KeyboardInterrupt:
            stage("Application closed with Ctrl+C")
