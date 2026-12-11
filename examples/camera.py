"""Build a tabletop camera from reusable parts. Run with ordinary Python."""

from math import cos, radians, sin
from pathlib import Path

from blender_sdk import (
    Box,
    Camera,
    Cylinder,
    Light,
    Material,
    Node,
    Render,
    Scene,
    Sphere,
    Torus,
)


def camera_scene(paint: str = "#f45c29") -> Scene:
    materials = (
        Material(name="Paint", color=paint, roughness=0.33, metallic=0.12),
        Material(name="Ivory", color="#fff1d8", roughness=0.32, metallic=0.22),
        Material(name="Chrome", color="#e3dfd6", roughness=0.24, metallic=0.86),
        Material(name="Rubber", color="#191e27", roughness=0.62),
        Material(name="Graphite", color="#323846", roughness=0.3, metallic=0.62),
        Material(name="Glass", color="#102336", roughness=0.14, metallic=0.62),
        Material(name="Iris", color="#267179", roughness=0.19, metallic=0.65),
        Material(name="Black", color="#060918", roughness=0.22),
        Material(name="Lamp", color="#ffac43", roughness=0.25),
        Material(name="Backdrop", color="#b4c8d9", roughness=0.85),
    )
    nodes = [
        Node(name="Body"),
        Node(
            name="Lens",
            parent="Body",
            location=(0.28, -0.55, 1.23),
            rotation=(90, 0, 0),
        ),
    ]

    def part(
        name,
        shape,
        at,
        finish,
        bevel=0,
        rotation=(0, 0, 0),
        parent="Body",
        smooth=False,
    ):
        nodes.append(
            Node(
                name=name,
                geometry=shape,
                location=at,
                material=finish,
                bevel=bevel,
                rotation=rotation,
                parent=parent,
                smooth=smooth,
            )
        )

    part("Shell", Box(size=(4, 1.16, 2.067)), (0, 0, 1.0335), "Paint", 0.162)
    part("Top seam", Box(size=(4.012, 1.174, 0.177)), (0, 0, 2.023), "Rubber", 0.079)
    part("Top plate", Box(size=(4.036, 1.2, 0.68)), (0, 0, 2.3025), "Ivory", 0.107)
    part(
        "Base plate", Box(size=(4.012, 1.162, 0.182)), (0, 0, 0.091), "Graphite", 0.085
    )
    part(
        "Hand grip",
        Box(size=(0.73, 0.49, 1.816)),
        (-1.542, -0.457, 1.059),
        "Rubber",
        0.175,
    )
    for i in range(9):
        part(
            f"Grip ridge {i}",
            Box(size=(0.027, 0.036, 1.49)),
            (-1.73 + 0.047 * i, -0.703, 1.06),
            "Graphite",
            0.013,
        )
    for side in (-1, 1):
        part(
            f"Strap pin {side}",
            Cylinder(radius=0.114, depth=0.16),
            (2.037 * side, 0, 1.78),
            "Chrome",
            0.018,
            (0, 90, 0),
        )
        part(
            f"Strap loop {side}",
            Torus(major_radius=0.135, minor_radius=0.026),
            (2.108 * side, 0, 1.656),
            "Graphite",
            rotation=(0, 90, 0),
            smooth=True,
        )

    # Build in lens-local space, with the optical axis along local Z.
    def disc(name, radius, depth, z, finish, bevel=0.012):
        part(
            name,
            Cylinder(radius=radius, depth=depth, segments=112),
            (0, 0, z),
            finish,
            bevel,
            parent="Lens",
        )

    disc("Bayonet", 1.018, 0.115, 0.082, "Chrome", 0.029)
    disc("Barrel", 0.952, 0.58, 0.404, "Graphite", 0.042)
    disc("Orange index band", 0.965, 0.046, 0.245, "Paint")
    disc("Focus collar", 0.976, 0.29, 0.477, "Rubber", 0.022)
    for i in range(72):
        angle = i * 5
        a = radians(angle)
        part(
            f"Focus flute {i:02}",
            Box(size=(0.045, 0.033, 0.236)),
            (-0.977 * sin(a), 0.977 * cos(a), 0.477),
            "Graphite",
            0.009,
            (0, 0, angle),
            "Lens",
        )
    disc("Front trim", 0.939, 0.082, 0.704, "Chrome", 0.02)
    disc("Front bezel", 0.893, 0.091, 0.74, "Rubber", 0.024)
    disc("Lens shade", 0.705, 0.047, 0.782, "Graphite")
    disc("Front glass", 0.607, 0.036, 0.808, "Glass")
    disc("Iris", 0.406, 0.019, 0.826, "Iris", 0.006)
    disc("Aperture", 0.306, 0.016, 0.842, "Black", 0.006)
    for r, z, finish in [
        (0.795, 0.782, "Graphite"),
        (0.656, 0.806, "Rubber"),
        (0.57, 0.823, "Iris"),
        (0.426, 0.827, "Black"),
    ]:
        part(
            f"Ring {r}",
            Torus(major_radius=r, minor_radius=0.013, segments=112),
            (0, 0, z),
            finish,
            parent="Lens",
            smooth=True,
        )
    for i, (x, y, r) in enumerate([(-0.215, 0.22, 0.085), (-0.069, 0.295, 0.032)]):
        part(
            f"Glint {i}",
            Sphere(radius=r),
            (x, y, 0.849),
            "Ivory",
            parent="Lens",
            smooth=True,
        )

    # Front controls, flash diffuser, rangefinder and shutter.
    part(
        "Flash surround",
        Box(size=(0.901, 0.115, 0.361)),
        (-1.281, -0.606, 2.316),
        "Graphite",
        0.057,
    )
    part(
        "Diffuser",
        Box(size=(0.785, 0.063, 0.259)),
        (-1.281, -0.657, 2.316),
        "Ivory",
        0.03,
    )
    for i in range(13):
        part(
            f"Fresnel {i}",
            Box(size=(0.022, 0.025, 0.23)),
            (-1.623 + i * 0.057, -0.69, 2.316),
            "Chrome",
            0.009,
        )
    for name, w, h, y, finish in [
        ("Finder", 0.673, 0.417, -0.616, "Rubber"),
        ("Finder rim", 0.506, 0.312, -0.667, "Chrome"),
        ("Eyepiece", 0.449, 0.265, -0.686, "Glass"),
    ]:
        part(name, Box(size=(w, 0.09, h)), (1.395, y, 2.323), finish, 0.044)
    for i, (x, r, finish) in enumerate(
        [(0.844, 0.08, "Lamp"), (0.607, 0.045, "Rubber")]
    ):
        part(
            f"Indicator {i}",
            Cylinder(radius=r, depth=0.061),
            (x, -0.608, 2.333),
            finish,
            0.014,
            (90, 0, 0),
        )
    for i, (x, finish) in enumerate([(-1.291, "Paint"), (1.322, "Graphite")]):
        part(
            f"Dial collar {i}",
            Cylinder(radius=0.348, depth=0.071),
            (x, 0, 2.662),
            "Rubber",
            0.016,
        )
        part(
            f"Dial {i}",
            Cylinder(radius=0.309, depth=0.146),
            (x, 0, 2.755),
            "Chrome",
            0.018,
        )
        part(
            f"Dial cap {i}",
            Cylinder(radius=0.232, depth=0.079),
            (x, 0, 2.839),
            finish,
            0.029,
        )
    for i in range(12):
        angle = i * 30
        a = radians(angle)
        part(
            f"Dial mark {i}",
            Box(size=(0.016, 0.064, 0.007)),
            (1.322 - 0.158 * sin(a), 0.158 * cos(a), 2.88),
            "Paint" if i == 0 else "Ivory",
            rotation=(0, 0, angle),
        )
    part("Table", Box(size=(100, 100, 0.2)), (0, 0, -0.1), "Backdrop", parent=None)
    return Scene(
        name="Pocket camera",
        nodes=tuple(nodes),
        materials=materials,
        camera=Camera(location=(5.4, -12.8, 6.1), target=(0, -0.24, 1.31), lens_mm=87),
        lights=(
            Light(
                name="Key",
                location=(-3.8, -4.7, 7.4),
                power=950,
                size=5,
                target=(0, 0, 1),
            ),
            Light(
                name="Fill", location=(5, -3, 4.1), power=410, size=4, color="#daeaff"
            ),
            Light(
                name="Rim", location=(1.4, 3.6, 6), power=970, size=3.8, color="#fff1df"
            ),
        ),
        render=Render(width=1200, height=900, samples=32, strength=0.47),
    )


if __name__ == "__main__":
    camera_scene().save(Path("camera.json"))
