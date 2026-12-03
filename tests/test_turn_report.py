from collections import deque

from genesis_agent import edit_history, paths, turn_report


def test_report_uses_tool_evidence_not_raw_data_and_stays_per_project(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "GENESIS_HOME", tmp_path / "home")
    work = tmp_path / "work"
    work.mkdir()
    secret = work / ".env"
    secret.write_text("SECRET=hidden", encoding="utf-8")
    turn_report.save(work, {"edited": [str(work / "app.py"), str(secret)]},
                     [("RUN_CMD", "pytest -q --token=do-not-store (rc=1)"),
                      ("RUN_CMD", "pytest -q"),
                      ("EDIT_FILE", "do-not-store")], "")
    data = turn_report.read(work)
    assert data is not None
    assert data["files"]["edited"] == ["app.py"]
    assert data["files_incomplete"]
    assert data["test_codes"] == [1, 0]
    assert data["after_test_operation"]
    assert "do-not-store" not in repr(data)
    assert turn_report.read(tmp_path / "different") is None
    turn_report.save(work, {}, [], "")
    assert turn_report.read(work) == data


def test_terminal_saves_current_turn_and_does_not_repeat_old_files(tmp_path, monkeypatch):
    import genesis_skills
    import genesis_terminal_agent as gta
    from genesis_agent import hooks

    monkeypatch.setattr(genesis_skills, "_WORKSPACE", tmp_path)
    monkeypatch.setattr(hooks, "fire", lambda *_: hooks.Outcome())

    def first(messages, user_input, ui, extra, **kwargs):
        path = tmp_path / "file.py"
        edit_history.record(path)
        path.write_text("x = 1", encoding="utf-8")
        ui.record_evidence([("RUN_CMD", "pytest -q")])
        return messages

    monkeypatch.setattr(gta, "_run_turn_once", first)
    msg = deque()
    gta.run_turn(msg, "do not store input", gta.RichTurnUI())
    assert turn_report.read(tmp_path)["files"]["created"] == ["file.py"]

    def stopped(messages, user_input, ui, extra, **kwargs):
        ui.stopped("cancel")
        return messages

    monkeypatch.setattr(gta, "_run_turn_once", stopped)
    gta.run_turn(msg, "another turn", gta.RichTurnUI())
    assert turn_report.read(tmp_path)["files"]["created"] == []
    assert turn_report.read(tmp_path)["stop"] == "cancel"
    assert "Няма потвърдено" in turn_report.render(tmp_path)
    # Същото ядро с друг интерфейс не записва терминалния отчет.
    current = turn_report.read(tmp_path)
    monkeypatch.setattr(gta, "_run_turn_once", first)
    gta.run_turn(msg, "remote style turn", gta.TurnUI())
    assert turn_report.read(tmp_path) == current


def test_broken_report_is_non_fatal(tmp_path):
    target = turn_report._location(tmp_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{", encoding="utf-8")
    assert turn_report.read(tmp_path) is None


def _repo(tmp_path):
    import shutil
    import subprocess

    import pytest
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    work = tmp_path / "repo"
    work.mkdir()

    def run(*args):
        subprocess.run([git, "-C", str(work), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", *args],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    run("init")
    (work / "app.py").write_text("value = 1", encoding="utf-8")
    run("add", "app.py")
    run("commit", "-m", "Fixture")
    return work, run


def test_resume_detects_edits_to_already_dirty_file_and_new_commit(tmp_path):
    work, git = _repo(tmp_path)
    f = work / "app.py"
    f.write_text("value = 2", encoding="utf-8")
    turn_report.save(work, {"edited": [str(f)]}, [("RUN_CMD", "pytest -q")], "")
    assert "съвпада с отчета" in turn_report.resume_note(work)
    f.write_text("value = 3", encoding="utf-8")
    assert "променил след отчета" in turn_report.resume_note(work)
    f.write_text("value = 2", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "Other session")
    assert "променил след отчета" in turn_report.resume_note(work)


def test_resume_never_treats_an_untracked_change_after_a_test_as_verified(tmp_path):
    work, _ = _repo(tmp_path)
    new = work / "new.py"
    new.write_text("value = 1", encoding="utf-8")
    turn_report.save(work, {"created": [str(new)]}, [("RUN_CMD", "pytest -q")], "")
    new.write_text("value = 2", encoding="utf-8")
    assert "променил след отчета" in turn_report.resume_note(work)
    turn_report.save(work, {"created": [str(new)]},
                     [("RUN_CMD", "pytest -q"), ("EDIT_FILE", "new.py")], "")
    assert "не потвърждава крайното" in turn_report.resume_note(work)
