import subprocess

import pytest

from cineforge.config import settings
from cineforge.core.exporter import export_to_srt, render_master_mp4
from cineforge.core.orchestrator import BudgetExceededError, VideoOrchestrator
from cineforge.mcp.server import add_shot, init_project, register_character, register_environment, run_pipeline
from cineforge.schemas.script import DialogueLine, Scene, Script
from cineforge.schemas.timeline import Shot, ShotList, ShotStatus


@pytest.mark.asyncio
async def test_end_to_end_mixed_engines_and_export(tmp_path, monkeypatch):
    from cineforge.config import settings
    monkeypatch.setattr(settings, "c2pa_cert_path", None)
    monkeypatch.setattr(settings, "c2pa_key_path", None)

    settings.workspace_dir = tmp_path
    pid = "ci_test_proj"
    init_project(pid, "CI Verification Film", budget_usd=1.0)
    register_character(pid, "c1", "Maya", "Cyberpunk architect, neon visor", "af_bella")
    register_environment(pid, "e1", "Lab", "Cool cyan volumetric lighting")
    add_shot(
        pid,
        "s1",
        1,
        1,
        1.5,
        "e1",
        "Maya inspecting timeline FORCE_QA_FAIL",
        character_ids=["c1"],
        dialogue_text="All systems nominal.",
        speaker_entity_id="c1",
        requires_lip_sync=True,
    )
    add_shot(pid, "s2", 1, 2, 1.0, "e1", "HTML Title", engine="html_motion", html_template_spec="<div>TITLE</div>")
    summary = await run_pipeline(pid, mode="mock")
    assert "ci_test_proj_master.mp4" in summary
    assert "Unsigned Provenance Sidecar" in summary
    assert (tmp_path / pid / "ci_test_proj_master.mp4").exists()
    assert (tmp_path / pid / "ci_test_proj_master.unsigned_c2pa.json").exists()
    assert (tmp_path / pid / "ci_test_proj.otio").exists()


def test_export_to_srt_timestamps_and_cut_alignment(tmp_path):
    """One entry per approved shot with dialogue, timed from the same cumulative cut points as the master
    (#3). A dialogue-less shot still advances the clock, and a QA-failed shot is left out entirely."""
    shotlist = ShotList(
        project_id="srt_proj",
        shots=[
            Shot(shot_id="s1", scene_number=1, order_index=1, duration_sec=2.0, env_id="e1",
                 visual_prompt="x", dialogue_line_id="line_s1", status=ShotStatus.APPROVED,
                 video_path="/tmp/s1.mp4"),
            Shot(shot_id="s2", scene_number=1, order_index=2, duration_sec=1.5, env_id="e1",
                 visual_prompt="x", status=ShotStatus.APPROVED, video_path="/tmp/s2.mp4"),
            Shot(shot_id="s3", scene_number=1, order_index=3, duration_sec=1.0, env_id="e1",
                 visual_prompt="x", dialogue_line_id="line_s3", status=ShotStatus.APPROVED,
                 video_path="/tmp/s3.mp4"),
            Shot(shot_id="s4", scene_number=1, order_index=4, duration_sec=5.0, env_id="e1",
                 visual_prompt="x", dialogue_line_id="line_s4", status=ShotStatus.QA_FAILED,
                 video_path="/tmp/s4.mp4"),
        ],
    )
    script = Script(
        project_id="srt_proj",
        logline="Test",
        target_duration_sec=60,
        scenes=[Scene(scene_number=1, env_entity_id="e1", summary="S1", estimated_duration_sec=9.5,
                      dialogue=[
                          DialogueLine(line_id="line_s1", speaker_entity_id="c1",
                                       raw_text="All systems nominal.", ssml_text="<speak/>"),
                          DialogueLine(line_id="line_s3", speaker_entity_id="c1",
                                       raw_text="Second line.", ssml_text="<speak/>"),
                          DialogueLine(line_id="line_s4", speaker_entity_id="c1",
                                       raw_text="Never shown.", ssml_text="<speak/>"),
                      ])],
    )
    out = export_to_srt(shotlist, script, tmp_path / "srt_proj.srt")
    assert out.read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:02,000\nAll systems nominal.\n\n"
        "2\n00:00:03,500 --> 00:00:04,500\nSecond line.\n"
    )


@pytest.mark.asyncio
async def test_pipeline_exports_srt_and_burns_subtitles(tmp_path, monkeypatch):
    """The mock pipeline writes the .srt next to the .otio, and render_master_mp4 can burn it into the
    picture (#3)."""
    monkeypatch.setattr(settings, "c2pa_cert_path", None)
    monkeypatch.setattr(settings, "c2pa_key_path", None)

    settings.workspace_dir = tmp_path
    pid = "srt_burn_proj"
    init_project(pid, "SRT Burn Film", budget_usd=1.0)
    register_character(pid, "c1", "Maya", "Cyberpunk architect, neon visor", "af_bella")
    register_environment(pid, "e1", "Lab", "Cool cyan volumetric lighting")
    add_shot(pid, "s1", 1, 1, 1.5, "e1", "Maya inspecting timeline FORCE_QA_FAIL",
             character_ids=["c1"], dialogue_text="All systems nominal.",
             speaker_entity_id="c1", requires_lip_sync=True)
    add_shot(pid, "s2", 1, 2, 1.0, "e1", "HTML Title", engine="html_motion",
             html_template_spec="<div>TITLE</div>")
    summary = await run_pipeline(pid, mode="mock")
    assert "SRT:" in summary
    srt = tmp_path / pid / "srt_burn_proj.srt"
    assert srt.exists()
    assert srt.read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:01,500\nAll systems nominal.\n"
    )

    bible, shotlist, _ = VideoOrchestrator(tmp_path / pid).load_state()
    with pytest.raises(ValueError, match="srt_path"):
        render_master_mp4(shotlist, bible, tmp_path / pid / "nope.mp4", burn_subtitles=True)
    burned, _ = render_master_mp4(
        shotlist, bible, tmp_path / pid / "burned.mp4", burn_subtitles=True, srt_path=srt
    )
    assert burned.exists()
    plain = tmp_path / pid / "srt_burn_proj_master.mp4"
    assert plain.exists()
    # the burned frame at 0.5 s (inside the captioned shot) differs from the plain one: the text is in the pixels
    def frame_md5(path):
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", "0.5", "-i", str(path),
               "-frames:v", "1", "-f", "framemd5", "-"]
        return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    assert frame_md5(burned) != frame_md5(plain)


def test_path_traversal_blocked(tmp_path):
    settings.workspace_dir = tmp_path
    with pytest.raises(ValueError, match="Invalid project_id"):
        init_project("../escape_attempt", "Malicious Project")


@pytest.mark.asyncio
async def test_budget_cap_enforced(tmp_path):
    settings.workspace_dir = tmp_path
    pid = "budget_proj"
    init_project(pid, "Tight Budget", budget_usd=0.01)
    register_environment(pid, "e1", "Lab", "Dim")
    add_shot(pid, "s1", 1, 1, 1.0, "e1", "Shot 1")
    add_shot(pid, "s2", 1, 2, 1.0, "e1", "Shot 2")
    with pytest.raises(BudgetExceededError):
        await run_pipeline(pid, mode="mock")
