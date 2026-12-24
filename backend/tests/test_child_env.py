from app.core.child_env import child_environment


def test_only_listed_names_and_the_programs_own_settings_are_passed_on(monkeypatch):
    monkeypatch.setenv("PATH", "/bin")
    monkeypatch.setenv("LC_ALL", "C")
    for name in ("SECRET_KEY", "DATABASE_URL", "GROQ_API_KEY", "A_SETTING_ADDED_LATER"):
        monkeypatch.setenv(name, "invented")
    found = child_environment({"SERVER_TOKEN": "for-this-program"})
    assert found["PATH"] == "/bin" and found["LC_ALL"] == "C"
    assert found["SERVER_TOKEN"] == "for-this-program"
    assert "invented" not in found.values()
