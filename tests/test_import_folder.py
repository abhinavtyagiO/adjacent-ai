import json
import shutil
import subprocess
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.ugc import evidence, live
from app.ugc.import_folder import run
from app.ugc.models import Creator
from app.video.models import MediaAsset
from tests.test_creative_workflow import seed
from tests.test_silent_ugc import FILES


def test_folder(client, factory, tmp_path, monkeypatch):
    for key, value in dict(
        UGC_LIVE_GENERATION_ENABLED="true",
        FAL_KEY="offline",
        UGC_GENERATION_SECONDS="6",
        UGC_WORKSPACE_MAX_CENTS="18",
        UGC_MAX_CENTS="18",
        UGC_OUTPUT_CENTS_PER_SECOND="2",
        UGC_INPUT_CENTS_PER_SECOND="1",
        API_ACCESS_TOKEN="test-creative-token",
        CREATIVE_WORKSPACE_ID=str(uuid4()),
        MEDIA_STORAGE_PATH=str(tmp_path / "storage"),
    ).items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    c = get_settings()
    monkeypatch.setattr(live.Fal, "submit", lambda *args: pytest.fail("paid submission"))
    client.headers["Authorization"] = "Bearer test-creative-token"
    brand, _ = seed(factory)
    root = tmp_path / "ugc"
    images = root / "creators" / "team"
    images.mkdir(parents=True)
    videos = root / "reactions" / "team"
    videos.mkdir(parents=True)
    portrait = images / "Lee.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(FILES / "creator.mp4"),
            "-frames:v",
            "1",
            str(portrait),
        ],
        check=True,
    )
    clip = root / "sample.mp4"
    shutil.copyfile(FILES / "reaction.mp4", clip)
    shutil.copyfile(clip, videos / "copy.mp4")
    manifest = tmp_path / "review.json"

    def scan(mode=None, only=None):
        return run(root, manifest, c, mode=mode, only=only)

    assert scan(only="creators")["pending"] == 1
    assert scan("apply")["pending"] == 2
    doc = json.loads(manifest.read_text())
    person, ref = doc["assets"].values()
    for entry in (person, ref):
        entry.update(
            reviewed=True,
            source="test illustration",
            generation_authorized=True,
            fal_authorized=True,
        )
        entry["rights"] = dict(
            analyze_visual=True,
            customer_preview=True,
            transfer_frames=True,
            license_reference="fixture",
        )
    person["metadata"].update(description="Test", appearance={"hair": "short"})
    ref.update(replacement_authorized=True)
    ref["metadata"].update(
        activity="Checking phone",
        expression="surprised",
        sequence=["look down", "eyes widen"],
        quality="test illustration",
        caption_y=0.36,
        start_ms=1000,
        end_ms=7000,
    )
    manifest.write_text(json.dumps(doc))
    with factory() as db:
        assert not db.scalar(select(MediaAsset))
    assert scan("apply")["imported"] == 1
    doc = json.loads(manifest.read_text())
    person, ref = doc["assets"].values()
    ref["metadata"]["end_ms"] = 4000
    manifest.write_text(json.dumps(doc))
    with monkeypatch.context() as patch:
        patch.setattr(evidence, "stage_preview", lambda *args: 1 / 0)
        assert scan("apply", "reactions")["failed"]
    with factory() as db:
        assert len(db.scalars(select(MediaAsset)).all()) == 1
    assert scan("apply")["imported"] == 1
    clip.rename(root / "renamed.mp4")
    assert scan("apply")["skipped"] == 3
    api = f"/v1/brands/{brand}/ugc"
    gallery = client.get(api + "/openings").json()
    assert gallery["people"][0]["name"] == "Lee"
    uid = gallery["references"][0]["id"]
    assert client.get(api + "/media/" + uid).status_code == 200
    with factory() as db:
        req, _ = live.direction(db, c, "lee", UUID(uid), 3)
        assert (req.settings["start_ms"], req.settings["end_ms"]) == (1000, 4000)
        original = db.get(MediaAsset, UUID(uid))
        before = (original.original_key, original.source_identity, original.permissions)
    doc = json.loads(manifest.read_text())
    person, ref = doc["assets"].values()
    person["metadata"]["contexts"] = ["unboxing"]
    ref["metadata"]["patterns"] = ["discovery"]
    person["reviewed"] = ref["reviewed"] = True
    manifest.write_text(json.dumps(doc))
    assert scan("enrich")["failed"] == 2
    assert scan()["pending"] == 2
    assert scan("enrich")["enriched"] == 2
    assert scan("enrich")["skipped"] == 3
    with factory() as db:
        row = db.get(MediaAsset, UUID(uid))
        assert (row.original_key, row.source_identity, row.permissions) == before
        assert row.details["ugc"]["moment"]["patterns"] == ["discovery"]
        assert db.get(Creator, "lee").data["contexts"] == ["unboxing"]
    shutil.copyfile(FILES / "silent.mp4", root / "renamed.mp4")
    (videos / "bad.mp4").write_bytes(b"broken")
    counts = scan("apply")
    assert counts["pending"] == counts["failed"] == 1
