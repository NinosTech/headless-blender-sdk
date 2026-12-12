"""Frame-addressed editing and the shot workflow, including the native worker."""

import json
import os
import shutil

import pytest

from blender_sdk import (
    Blender,
    Box,
    Camera,
    Frame,
    Keyframe,
    Light,
    Limits,
    Node,
    Render,
    Scene,
    Timeline,
    Toolbox,
    Track,
    apply_edits,
    diff,
)


def shot():
    return Scene(
        nodes=(Node(name="Group"), Node(name="Block", geometry=Box(), parent="Group")),
        camera=Camera(location=(4, 0, 3)),
        lights=(Light(name="Key", location=(2, -3, 4)),),
        render=Render(width=144, height=96, samples=1),
        constraints=(Frame(name="Crop", subject="Group", margin=0.1),),
        timeline=Timeline(
            end=5,
            fps=12,
            tracks=(
                Track(
                    object="Camera",
                    channel="orbit",
                    keys=(Keyframe(frame=5, value=180),),
                ),
                Track(
                    object="Group",
                    channel="location",
                    easing="smooth",
                    keys=(Keyframe(frame=5, value=(4, 0, 0)),),
                ),
                Track(
                    object="Block",
                    channel="rotation",
                    keys=(Keyframe(frame=5, value=(0, 0, 60)),),
                ),
                Track(
                    object="Key",
                    channel="power",
                    easing="hold",
                    keys=(Keyframe(frame=3, value=200),),
                ),
            ),
        ),
    )


def test_motion_is_immutable_and_has_one_authored_first_pose():
    scene = shot()
    assert scene.at(1) == scene.updated(timeline=None)
    assert scene.at(3).camera.location == pytest.approx((0, 4, 3))
    assert scene.at(2).nodes[0].location == (0.625, 0, 0)
    assert scene.at(2).lights[0].power == 500
    assert scene.at(4).lights[0].power == 200
    assert scene.at(5).nodes[1].rotation == (0, 0, 60)
    assert scene.at(5).timeline is None and scene.timeline.end == 5
    assert "timeline" not in scene.at(3).model_dump()
    for frame in (True, 0, 6):
        with pytest.raises(ValueError):
            scene.at(frame)


def test_change_keys_and_retarget_references():
    original = shot()
    key = {"op": "key", "object": "Block", "channel": "rotation", "frame": 3}
    scene = apply_edits(original, [{**key, "value": [0, 0, 90]}])
    assert scene.at(3).nodes[1].rotation[2] == 90
    assert diff(original, scene)["timeline"]["tracks"] == [
        {"object": "Block", "channel": "rotation", "change": "changed"}
    ]
    assert apply_edits(scene, [{**key, "value": None}]) == original
    renamed = apply_edits(
        original,
        [
            {"op": "rename", "name": "Block", "to": "Piece"},
            {"op": "set", "field": "camera", "changes": {"name": "Eye"}},
            {"op": "untrack", "object": "Key", "channel": "power"},
        ],
    )
    assert [t.object for t in renamed.timeline.tracks] == ["Eye", "Group", "Piece"]
    assert (
        len(
            apply_edits(
                renamed, [{"op": "remove", "name": "Piece", "cascade": True}]
            ).timeline.tracks
        )
        == 2
    )
    assert apply_edits(original, [{"op": "animate", "timeline": None}]) == original.at(
        1
    )


def test_channel_contracts_and_export_limits(tmp_path):
    scene = shot()
    with pytest.raises(ValueError, match="duplicate track"):
        scene.timeline.updated(tracks=scene.timeline.tracks * 2)
    with pytest.raises(ValueError, match="requires XYZ"):
        Track(object="Block", channel="location", keys=(Keyframe(frame=2, value=3),))
    with pytest.raises(ValueError, match="unsupported channel"):
        scene.updated(
            timeline=Timeline(
                end=3,
                tracks=(
                    Track(
                        object="Block",
                        channel="orbit",
                        keys=(Keyframe(frame=3, value=90),),
                    ),
                ),
            )
        )
    with pytest.raises(ValueError, match="timeline"):
        Blender().build(scene.at(1), tmp_path / "bad", formats=("mp4",))
    with pytest.raises(ValueError, match="even"):
        Blender().build(
            scene.updated(render=scene.render.updated(width=145)),
            tmp_path / "bad",
            formats=("mp4",),
        )
    with Toolbox(tmp_path, limits=Limits(max_video_sample_pixels=1)) as tools:
        tools.project.commit(scene, base=0, message="Start")
        assert (
            "video budget"
            in tools.call("scene_export", {"formats": ["mp4"]}).data["message"]
        )
        assert tools.call(
            "scene_inspect",
            {"collection": "timeline", "names": ["Key"], "channel": "power"},
        ).data["items"] == [{"frame": 3, "value": 200}]


@pytest.mark.blender
@pytest.mark.skipif(
    not shutil.which(os.getenv("BLENDER_BIN", "blender")), reason="requires Blender"
)
def test_follow_review_and_publish_in_one_session(tmp_path):
    with Toolbox(tmp_path, blender=Blender(threads=2)) as tools:
        s = shot()
        tools.project.commit(s, base=0, message="Start")
        draft = tools.call(
            "scene_follow", {"base": 1, "subject": "Group", "commit": False}
        )
        assert draft.ok, draft.data
        assert tools.project.head == 1 and draft.data["tracking"]["samples"] == 5
        ref = {"revision": draft.data["revision"]}
        scene = tools.project.get(ref["revision"]).scene
        assert scene.at(5).camera.target == pytest.approx((4, 0, 0))
        board = tools.call(
            "scene_storyboard",
            {**ref, "frames": [1, 3, 5], "checks": True, "size": 144, "samples": 1},
        )
        assert board.ok, board.data
        assert not any(row["unmet"] for row in board.data["frames"])
        assert board.images[0].read_bytes().startswith(b"\x89PNG")
        measured = tools.call("scene_measure", {**ref, "frame": 3, "names": ["Block"]})
        assert measured.data["nodes"]["Block"]["world_matrix"][0][3] == pytest.approx(2)
        assert (
            tools.call("scene_pick", {**ref, "frame": 5, "x": 0.5, "y": 0.5}).data[
                "hit"
            ]["name"]
            == "Block"
        )
        out = tools.session.build(
            scene, tmp_path / "export", formats=("mp4", "blend", "glb", "png")
        )
        assert out.artifacts["mp4"].read_bytes()[4:8] == b"ftyp"
        assert out.manifest["animation"]["frames"] == 5
        data = out.artifacts["glb"].read_bytes()
        doc = json.loads(data[20 : 20 + int.from_bytes(data[12:16], "little")])
        assert len(doc["animations"]) == 1
        assert len(doc["animations"][0]["channels"]) >= 3
        assert tools.session.measure(scene)["nodes"]["Block"]["bounds"][
            0
        ] == pytest.approx([-0.5] * 3)
        ortho = s.updated(camera=s.camera.updated(ortho_scale=10))
        tight = tools.session.follow(ortho, "Group", mode="tight", step=2)
        assert tight.camera.ortho_scale < 10
        assert tools.session.check(tight.at(3))["satisfied"]
