import os
import sys
import tempfile
from pathlib import Path

# evals/ sits next to waku/, not inside it — make both importable when
# running `pytest evals` from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# Every test gets a throwaway home. Without this, a test that builds Settings()
# resolves to the repo's ./.waku (a maintainer's real memory) or to the
# person's real ~/.waku. Set before waku.config is imported, so a .env that
# names WAKU_HOME cannot override it. Tests of the resolution rules pass their
# own env, cwd and user_home.
os.environ["WAKU_HOME"] = tempfile.mkdtemp(prefix="waku-evals-")

# `waku connections` asks Slack about these two tokens (spec 025). Set to
# empty before waku.config loads a .env, which never overrides a variable
# that is set: a maintainer's real tokens never reach Slack from a test.
os.environ["SLACK_APP_TOKEN"] = ""
os.environ["SLACK_BOT_TOKEN"] = ""

# Whether a model server answers on this computer depends on the computer: a
# maintainer with Ollama running would see Local as set up, and CI would not.
# Off for every test; test_local_server_answers.py turns it on for itself.
os.environ["WAKU_LOCAL_PROBE"] = "0"

# Graph workflows add a model call to some turns, so a maintainer whose .env
# turns them on saw test_browser_agent.py fail while CI passed. Off for every
# test; a test of the workflows turns them on for itself.
os.environ["WAKU_GRAPH_WORKFLOWS"] = ""

# DeepEval reports usage to its maker unless told not to. The judge evals are
# the only code here that imports it, and nothing in this repo phones home.
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "YES"
