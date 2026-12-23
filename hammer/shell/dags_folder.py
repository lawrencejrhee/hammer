"""Where generated DAGs are linked and looked up and what they are called, so the build and `sledgehammer run` agree."""
import configparser
import hashlib
import os
import re

# hammer/shell/dags_folder.py -> the checkout root is three levels up.
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def dag_id_of(obj_dir, user):
    """The DAG id of the build in this folder, when the config names none: sledgehammer_<path of the folder>_<user>.

    The path starts below the home folder when it is in there, and has dots for its slashes, as Airflow allows none.
    A path with other characters that it does not allow, or too long for the file names that hold the id, gets a
    checksum in front, so that two such builds never have one id.
    """
    path, home = os.path.realpath(obj_dir), os.path.join(os.path.realpath(os.path.expanduser("~")), "")
    path = (path[len(home):] if path.startswith(home) else path).strip("/").replace("/", ".")
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", path)[-140:]
    if name != path:
        name = f"{hashlib.sha256(os.fsencode(path)).hexdigest()[:8]}.{name}"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", f"sledgehammer_{name}_{user}")


def has_last_folder_only(dag_id, obj_dir, user):
    """Whether a DAG is called after the last folder of its path only, so that other builds can have that id too."""
    last = os.path.basename(os.path.realpath(obj_dir))
    return dag_id == re.sub(r"[^A-Za-z0-9_.-]", "_", f"sledgehammer_{last}_{user}") != dag_id_of(obj_dir, user)


def dag_id_in(dag_file):
    """The id that this generated DAG has, or None."""
    try:
        with open(dag_file) as f:
            found = re.search(r"^    dag_id='(.*)',$", f.read(), re.M)
    except (OSError, UnicodeDecodeError):
        return None
    return found.group(1) if found else None


def resolve_dags_folder():
    """(folder, where it came from).

    Order: $HAMMER_DAGS_FOLDER, $AIRFLOW__CORE__DAGS_FOLDER, [core] dags_folder in
    airflow.cfg ($AIRFLOW_CONFIG, else $AIRFLOW_HOME/airflow.cfg), then
    $AIRFLOW_HOME/dags. AIRFLOW_HOME defaults to the checkout, where the
    sledgehammer launcher pins it. Values are read as Airflow reads them:
    %(name)s interpolation in the file, then $VARS and ~, repeated until nothing
    changes, with $AIRFLOW_HOME meaning that folder. Reads the file rather than
    asking the airflow CLI, so it is fast and needs no airflow install.
    """
    def expand_env(value: str) -> str:
        for _ in range(16):
            new = os.path.expanduser(os.path.expandvars(value))
            if new == value:
                break
            value = new
        return value

    home = expand_env(os.environ.get("AIRFLOW_HOME") or REPO)

    def expand(value: str) -> str:
        return expand_env(re.sub(r"\$(?:\{AIRFLOW_HOME\}|AIRFLOW_HOME(?!\w))", lambda m: home, value))

    for var in ("HAMMER_DAGS_FOLDER", "AIRFLOW__CORE__DAGS_FOLDER"):
        if os.environ.get(var):
            return expand(os.environ[var]), f"${var}"
    cfg = expand_env(os.environ.get("AIRFLOW_CONFIG") or os.path.join(home, "airflow.cfg"))
    parser = configparser.ConfigParser()
    try:
        parser.read(cfg)
        got = parser.get("core", "dags_folder", fallback="").strip()
    except configparser.Error:
        got = ""
    if got:
        return expand(got), cfg
    return os.path.join(home, "dags"), "$AIRFLOW_HOME/dags"
