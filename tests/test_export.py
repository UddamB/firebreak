import json

import pytest

from firebreak.export import export_demo, prepare_site
from firebreak.settings import Settings
from firebreak.sim import SCENARIOS


async def test_the_static_demo_records_every_branch(tmp_path):
    out = tmp_path / "site"
    settings = Settings(_env_file=None, model="offline", offline_think_time=0)
    await export_demo(prepare_site(out), settings)

    assert "data-recorded" in (out / "index.html").read_text(encoding="utf-8")
    for scenario_id in SCENARIOS:
        tree = json.loads((out / "recordings" / f"{scenario_id}.json").read_text(encoding="utf-8"))
        offered = {o["id"] for o in tree["events"][-1]["options"]}
        assert set(tree["branches"]) == offered | {"take_over"}


def test_export_will_not_replace_a_folder_it_did_not_make(tmp_path):
    (tmp_path / "precious.txt").write_text("keep me")
    with pytest.raises(SystemExit):
        prepare_site(tmp_path)
    assert (tmp_path / "precious.txt").exists()
