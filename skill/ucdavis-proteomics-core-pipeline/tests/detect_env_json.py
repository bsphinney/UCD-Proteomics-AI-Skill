"""Write the detect_env.sh JSON for a test that resolves a DIA-NN search but never runs DIA-NN.

These tests build a bundle (resolve_defaults.py, then provenance.py) and read what it records;
no DIA-NN is started. resolve_defaults refuses a DIA engine the machine cannot run, and a Mac
without Docker cannot ("no macOS build exists and Docker is not installed"), so on such a Mac
every one of these tests failed with an error although nothing they check depends on it.

    from detect_env_json import write_env
    write_env(os.path.join(tmp, "env.json"))

This is the machine's own detect_env.sh output. Only when it says DIA-NN cannot run here is that
one engine entry marked available, so the test reads like one on a Linux or a Docker-equipped
machine; everything else (os, arch, runtime, the other engines) stays as detected.
"""
import json
import os
import subprocess

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")


def write_env(path):
    """Run detect_env.sh into `path`; mark DIA-NN available when this machine cannot run it."""
    r = subprocess.run(["bash", os.path.join(SCRIPTS, "detect_env.sh")], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, text=True, check=True)
    env = json.loads(r.stdout)
    diann = (env.get("engines") or {}).get("diann")
    if isinstance(diann, dict) and not diann.get("available"):
        diann["available"] = True
        diann["note"] = "test fixture: DIA-NN is not started by this test, only resolved"
    with open(path, "w") as fh:
        json.dump(env, fh)
    return path
