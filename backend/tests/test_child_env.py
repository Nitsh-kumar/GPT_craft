from uuid import uuid4

from app.core.child_env import child_environment


def test_only_listed_names_and_the_programs_own_settings_are_passed_on(monkeypatch):
    monkeypatch.setenv("PATH", "/bin")
    monkeypatch.setenv("LC_ALL", "C")
    private = uuid4().hex
    for name in ("SECRET_KEY", "DATABASE_URL", "GROQ_API_KEY", "A_SETTING_ADDED_LATER"):
        monkeypatch.setenv(name, private)
    found = child_environment({"SERVER_OPTION": "for-this-program"})
    assert found["PATH"] == "/bin" and found["LC_ALL"] == "C"
    assert found["SERVER_OPTION"] == "for-this-program"
    assert private not in found.values()
