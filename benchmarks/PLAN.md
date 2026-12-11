# Static shot benchmark protocol

Which camera tools can compose a clear shot while leaving the set intact? Start with an object or assembly of known identity, a perspective camera, and opaque geometry. Keep the lens, aspect ratio, meshes, materials, and lights fixed. Only move and aim the camera.

1. **Clear set** — retain the original viewing direction within 0.1°. Measure how closely each fit fills the image across non-box shapes, rotated meshes, asymmetric groups and aspect ratios.
2. **Cluttered set** — allow a new direction. Grade the shot against the same framing brief, require at least 90% of the subject silhouette to be visible, and record angular deviation. Include controls such as a blocker behind the subject. Score an offered but obstructed shot separately from a refusal.
3. **Enclosed set** — no exterior view can see the subject. Count explicit refusals separately. An exception or an invalid proposal never counts as a refusal.

The brief asks for 80% fill on the longer projected dimension and 10% padding per edge. Accept 75–85% fill with at least 7.5% padding on each edge. Reopen the same fixture for each case and use Blender's own camera projection on all evaluated vertices. Measure the visible fraction by comparing first hits in the full scene to first hits on the isolated subject from the same pose, using a separate judge. The subject includes all its parts. Score binary completion as well as individual metrics. No image aesthetics or model quality is inferred.

Compare the original SDK, Blender's native fit, another implementation with its normal box inputs and with evaluated vertices, and a specialist coverage search on the open-angle tasks. Where a tool doesn't implement a goal, label the adaptation or omit it from that comparison. Keep full results, including ties. Seek a reproducible advantage on one narrow task before further SDK work. Test any new search on a second seed after development.

## Follow-up challenges

After the development run (seed 41), add a strong scripted control. Give Blender's native fit a grid of horizontal and vertical orbit angles and an independent, coarser silhouette test. Compare the accepted views' deviations from the requested direction on paired successes. Use seed 97531 for replication and seed 20261212 for a separate set of 24 multi-part subjects with multiple foreground objects. These are procedural variations, not independent artists' scenes.
