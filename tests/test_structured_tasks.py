import ordenar


def test_structured_task_builds_plan_without_text_parser(monkeypatch):
    captured = {}
    monkeypatch.setattr(ordenar, "execute_plan", lambda plan: captured.update(plan))
    payload = {
        "action": "shorts",
        "file": "/tmp/source.mp4",
        "files": ["/tmp/source.mp4"],
        "margin": "0.2s",
        "threshold": "5%",
        "count": 4,
        "clip_len": 42,
        "max_words": 3,
        "sub_style": "dinamico",
        "formato": "vertical",
        "seguimiento": True,
        "whisper_device": "cpu",
        "highlights": False,
        "make_xml": False,
    }
    ordenar.execute_structured_task(payload)
    assert captured["action"] == "shorts"
    assert captured["file"] == "/tmp/source.mp4"
    assert captured["count"] == 4
    assert captured["clip_len"] == 42
    assert captured["highlights"] is False
    assert captured["make_xml"] is False
    assert ordenar.CFG["whisper"]["device"] == "cpu"


def test_structured_iteration_bypasses_text_parser(monkeypatch):
    captured = {}
    monkeypatch.setattr(ordenar, "execute_iteration", lambda plan: captured.update(plan))
    ordenar.execute_structured_task({"action": "iterar", "idx": 2, "clip_len": 60, "sub_style": "limpio"})
    assert captured["action"] == "iterar"
    assert captured["idx"] == 2
    assert captured["clip_len"] == 60
    assert captured["sub_style"] == "limpio"
