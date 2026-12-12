"""Place two instances of a real GLB, then restyle and frame the arrangement."""

import argparse
from pathlib import Path

from blender_sdk import (
    CSG,
    Asset,
    Blender,
    Boolean,
    Box,
    Camera,
    Cylinder,
    Frame,
    Keyframe,
    Light,
    Material,
    Node,
    Placement,
    Project,
    Render,
    Scene,
    Support,
    Timeline,
    Track,
    apply_edits,
)


def arrange(asset: Asset) -> Scene:
    materials = (
        Material(name="Porcelain", color="#d5d4cb", roughness=0.54),
        Material(name="Ink", color="#23354a", roughness=0.51),
        Material(name="Studio", color="#839aa7", roughness=0.7),
        Material(
            name="Tangerine", color="#fa6129", roughness=0.3, metallic=0.22, coat=0.3
        ),
        Material(name="Warm silver", color="#f9dfb4", roughness=0.2, metallic=0.8),
    )
    scene = Scene(
        name="Twin editions",
        nodes=(
            Node(name="Cameras"),
            Node(
                name="Ground",
                geometry=Box(size=(160, 160, 0.2)),
                location=(0, 0, -0.1),
                material="Studio",
            ),
            Node(
                name="Plinth A",
                geometry=CSG(
                    base=Cylinder(radius=2.15, depth=0.44, segments=144),
                    steps=(
                        Boolean(
                            operation="difference",
                            geometry=Cylinder(radius=1.89, depth=1, segments=144),
                            location=(3.19, 1.34, 0),
                        ),
                    ),
                ),
                location=(-1.57, 0.8, 0.22),
                bevel=0.033,
                material="Porcelain",
            ),
            Node(
                name="Plinth B",
                geometry=Cylinder(radius=1.87, depth=1.25, segments=144),
                location=(1.62, 2.14, 0.625),
                bevel=0.035,
                material="Ink",
            ),
            *asset.nodes(
                Placement(
                    name="Orange",
                    parent="Cameras",
                    size=3.15,
                    location=(-1.6, 0.36, 1),
                    rotation=(0, 0, -11),
                )
            ),
            *asset.nodes(
                Placement(
                    name="Forest",
                    parent="Cameras",
                    size=2.77,
                    location=(1.62, 2.12, 1.5),
                    rotation=(0, 0, 22),
                )
            ),
        ),
        materials=materials,
        camera=Camera(location=(4.5, -14, 7.7), target=(0, 1, 1.7), lens_mm=80),
        lights=(
            Light(
                name="Key", location=(-4, -5, 8), target=(0, 1, 1), power=1150, size=5
            ),
            Light(
                name="Strip",
                location=(5, -2, 6),
                target=(0, 1, 1),
                power=520,
                size=3,
                color="#c6e0ff",
            ),
            Light(
                name="Rim",
                location=(1, 6, 7),
                target=(0, 1, 1),
                power=1050,
                size=4,
                color="#ffdfbe",
            ),
        ),
        render=Render(width=1080, height=720, samples=20, strength=0.44),
        constraints=(
            Support(name="On front step", subject="Orange", target="Plinth A"),
            Support(name="On back step", subject="Forest", target="Plinth B"),
            Frame(name="Both", subject="Cameras", min_fill=0.74, margin=0.105),
        ),
    )
    return apply_edits(
        scene,
        [
            {
                "op": "repaint",
                "root": "Orange",
                "source": "Paint",
                "material": "Tangerine",
            },
            {
                "op": "repaint",
                "root": "Forest",
                "source": "Chrome",
                "material": "Warm silver",
            },
        ],
    )


def direct(scene: Scene) -> Scene:
    """A four-second studio loop with a moving camera and two turntables."""
    return scene.updated(
        render=scene.render.updated(width=960, height=640, samples=12),
        constraints=tuple(
            rule.updated(margin=0.09, min_fill=0.70)
            if isinstance(rule, Frame)
            else rule
            for rule in scene.constraints
        ),
        timeline=Timeline(
            end=96,
            fps=24,
            tracks=(
                Track(
                    object=scene.camera.name,
                    channel="orbit",
                    easing="smooth",
                    keys=(Keyframe(frame=49, value=-14), Keyframe(frame=96, value=0)),
                ),
                Track(
                    object=scene.camera.name,
                    channel="lens_mm",
                    easing="smooth",
                    keys=(Keyframe(frame=49, value=84), Keyframe(frame=96, value=80)),
                ),
                Track(
                    object="Orange",
                    channel="rotation",
                    easing="smooth",
                    keys=(
                        Keyframe(frame=43, value=(0, 0, 19)),
                        Keyframe(frame=96, value=(0, 0, -11)),
                    ),
                ),
                Track(
                    object="Forest",
                    channel="rotation",
                    easing="smooth",
                    keys=(
                        Keyframe(frame=54, value=(0, 0, 40)),
                        Keyframe(frame=96, value=(0, 0, 22)),
                    ),
                ),
                Track(
                    object="Rim",
                    channel="power",
                    easing="smooth",
                    keys=(
                        Keyframe(frame=46, value=1750),
                        Keyframe(frame=96, value=1050),
                    ),
                ),
            ),
        ),
    )


def run(folder: Path, motion: bool = False) -> None:
    folder.mkdir(parents=True)
    project = Project(folder)
    engine = Blender(assets=project.assets, threads=8, timeout=1800)
    asset = project.assets.import_file(
        Path(__file__).resolve().parents[1] / "docs/camera.glb", blender=engine
    )
    scene = arrange(asset)
    with engine.session() as session:
        result = session.repair(scene)
        if not result.ok:
            raise RuntimeError(result.reason)
        scene = result.scene
        project.commit(scene, base=0, message="Two coordinated finishes")
        if motion:
            scene = direct(scene)
            project.commit(scene, base=1, message="Direct the studio loop")
            scene = session.follow(scene, "Cameras")
            project.commit(scene, base=2, message="Keep both cameras in frame")
            board = session.storyboard(
                scene, frames=(1, 20, 38, 51, 68, 83), size=448, samples=6, checks=True
            )
            print(board.save(folder / "review") / "storyboard.png", flush=True)
        out = session.build(
            scene,
            folder / "export",
            formats=("png", "blend", "glb", "mp4")
            if motion
            else ("png", "blend", "glb"),
        )
        print(out.artifacts["mp4" if motion else "png"])
        print(out.pack())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--motion", action="store_true", help="Render the four-second loop"
    )
    args = parser.parse_args()
    run(args.folder, args.motion)
