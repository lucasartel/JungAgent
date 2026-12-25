"""Cross-process and canonical-root tests for resolve_agent_diary_dir."""
from __future__ import annotations

from pathlib import Path

import instance_config
from agent_diary import resolve_agent_diary_dir


def test_resolve_agent_diary_dir_is_stable_across_processes_sharing_root(tmp_path):
    import json
    import os
    import subprocess
    import sys
    import textwrap

    shared_root = tmp_path / "agent"
    repo_root = str(Path(__file__).resolve().parents[1])

    child_code = textwrap.dedent(
        """
        import json
        import os
        from pathlib import Path
        import agent_diary
        import instance_config

        root = Path(os.environ["TEST_SHARED_ROOT"])
        proc_inst = os.environ["AGENT_INSTANCE"]
        marker = os.environ.get("TEST_WRITE_MARKER")
        own = agent_diary.resolve_agent_diary_dir(root)
        explicit = agent_diary.resolve_agent_diary_dir(root, agent_instance=proc_inst)
        v1 = agent_diary.resolve_agent_diary_dir(root, agent_instance="jung_v1")
        openbot = agent_diary.resolve_agent_diary_dir(root, agent_instance="jung_openbot")
        if marker:
            own.mkdir(parents=True, exist_ok=True)
            (own / "profile.md").write_text(marker, encoding="utf-8")
        profile_file = own / "profile.md"
        print(json.dumps({
            "default_instance": instance_config.DEFAULT_AGENT_INSTANCE,
            "process_instance": instance_config.AGENT_INSTANCE,
            "own": str(own),
            "explicit": str(explicit),
            "v1": str(v1),
            "openbot": str(openbot),
            "own_profile": profile_file.read_text(encoding="utf-8") if profile_file.exists() else None,
        }))
        """
    )

    def _run_in_process(process_instance: str, write_marker: str | None = None) -> dict:
        env = os.environ.copy()
        env["AGENT_INSTANCE"] = process_instance
        env["INSTANCE_ID"] = process_instance
        env["AGENT_DIARY_DIR"] = str(shared_root)
        env["ADMIN_USER_ID"] = "admin-main"
        env["TEST_SHARED_ROOT"] = str(shared_root)
        if write_marker is not None:
            env["TEST_WRITE_MARKER"] = write_marker
        else:
            env.pop("TEST_WRITE_MARKER", None)
        proc = subprocess.run(
            [sys.executable, "-c", child_code],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])

    proc_v1 = _run_in_process("jung_v1", write_marker="PROC-V1-MARKER")
    proc_openbot = _run_in_process("jung_openbot", write_marker="PROC-OPENBOT-MARKER")
    proc_other = _run_in_process("jung_alpha", write_marker="PROC-ALPHA-MARKER")

    expected_v1 = str(shared_root)
    expected_openbot = str(shared_root / "instances" / "jung_openbot")
    expected_alpha = str(shared_root / "instances" / "jung_alpha")

    for res in (proc_v1, proc_openbot, proc_other):
        assert res["default_instance"] == "jung_v1"
        assert res["v1"] == expected_v1
        assert res["openbot"] == expected_openbot

    assert proc_v1["own"] == expected_v1
    assert proc_v1["explicit"] == expected_v1
    assert proc_openbot["own"] == expected_openbot
    assert proc_openbot["explicit"] == expected_openbot
    assert proc_other["own"] == expected_alpha
    assert proc_other["explicit"] == expected_alpha

    assert proc_v1["own_profile"] == "PROC-V1-MARKER"
    assert proc_openbot["own_profile"] == "PROC-OPENBOT-MARKER"
    assert proc_other["own_profile"] == "PROC-ALPHA-MARKER"

    # Re-read in both processes to confirm neither overwrote or read the other's file.
    reread_v1 = _run_in_process("jung_v1")
    reread_openbot = _run_in_process("jung_openbot")
    assert reread_v1["own_profile"] == "PROC-V1-MARKER"
    assert reread_openbot["own_profile"] == "PROC-OPENBOT-MARKER"


def test_resolve_agent_diary_dir_fails_closed_without_canonical_root(monkeypatch, tmp_path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    assert (
        resolve_agent_diary_dir(tmp_path, agent_instance="jung_v1")
        == tmp_path / "instances" / "jung_v1"
    )
    assert (
        resolve_agent_diary_dir(tmp_path, agent_instance=None)
        == tmp_path / "instances" / "jung_v1"
    )
