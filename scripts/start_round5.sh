#!/bin/bash
# Starts the round-5 builder supervisor fully detached (survives the CVA app quitting or crashing).
# Stop everything: kill "$(cat build/supervisor.pid)"   (it also stops the running claude process)
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
/usr/bin/python3 -c "import subprocess,sys; p=subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, \
stdout=open('build/supervisor.out','ab'), stderr=subprocess.STDOUT, start_new_session=True); print('supervisor pid', p.pid)" \
  /usr/bin/python3 scripts/supervise_builder.py --plan BUILD_PLAN_5.md --done build/round5.done --hours "${HOURS:-14}"
