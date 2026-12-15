import json
import subprocess
import sys


def test_importing_workers_does_not_load_sdk_dotenv_or_elevate_runtime_credentials():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os,sys,json; from app.workers import runner,tasks; "
                "print(json.dumps({'sdk_imported':'pymilvus' in sys.modules,"
                "'postgres_env_loaded':'POSTGRES_USER' in os.environ}))"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == {"sdk_imported": False, "postgres_env_loaded": False}
