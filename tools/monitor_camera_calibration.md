# Calibrate against the monitor

From the project directory, run:

```sh
./tools/run_monitor_camera_calibration.sh
```

The launcher installs its Python packages in a private virtual environment on first use. It needs Linux with X11, XRandR, Python with Tk and venv, and a recent Android platform-tools ADB. On Debian or Ubuntu the Python system packages are `python3-tk` and `python3-venv`.

Enable Android wireless debugging and pair the phone with this computer. Unlock it and grant camera permission to **Monitor Camera Calibration** if Android prompts. The desktop guide installs the standalone companion if missing. It has a separate Android package and shares only the Camera2 implementation with Studio. Use `--install` to reinstall the current build, or `--install /path/to/apk` to use another build of this companion. If ADB does not discover the phone, append `--serial IP:PORT` using the connection port shown in Android's Wireless debugging screen.

Place the phone in landscape around 40 cm from the monitor with the whole tripod on the desk. The computer shows just the calibration pattern. Read the live view, movement instructions and progress on the phone. Leave the phone untouched. Once enough markers are visible and the image is steady, the guide captures both modes. It then shifts the pattern automatically when that adds coverage, or shows you the next tripod move. A new position needs a visibly different view before capture starts. Move the whole tripod to the floor if you need more space.

After the first view, the guide estimates your phone’s position and tilt from the visible markers. It picks another view using predicted image coverage and how much that view would help constrain the camera model. It favors sideways moves at the current tripod height and asks for a height change only when easier nearby views are unlikely to give comparable information. Move the tripod as shown on the phone, then turn it toward the monitor. The phone shows the remaining tripod movement in centimeters and how many degrees to turn, tilt or roll. These estimates update as you move. The cyan GOAL outline is a suggestion. The amber LIVE outline shows the current view and turns green when it is close enough. The guide also accepts a nearby steady view that adds enough tilt. It considers 27 pattern layouts and can capture up to two extra layouts from the same position when they are predicted to fill coverage gaps. Those extra layouts count as one tripod position for validation.

The phone shows the current quality for both modes. After four distinct views, it shows the worst held-out error, coverage and distortion-map stability in pixels. The guide keeps offering views after the target is met. You decide when to finish. On the computer, **Enter** accepts the current view as soon as the target is visible and steady, **Space** pauses or resumes, **Right Arrow** skips and **Escape** finishes. If the accepted view is effectively the same as one already captured, it counts under that tripod position. The guide avoids suggesting completed views and goals you skipped or overrode for the rest of the session. The terminal prints the session time, capture count, quality and coverage for both modes, and the saved report path.

The Acer X34A profile defaults to a 3800 mm horizontal radius and reads the active width and height from the display. To override it, use `--radius-mm` or `--screen-mm WIDTH HEIGHT`. Other monitors require a radius override, with `--radius-mm 0` for flat monitors. To estimate a radius, hold a straightedge across the screen, measure the distance between the two contact points and the gap at their midpoint, and use radius = chord² / (8 × gap) + gap / 2, with all lengths in mm.

By default the program meters still focus at the first usable burst and locks it across both modes. For a calibration that matches a specific capture profile, pass `--photo-focus` and `--video-focus` in diopters. A fixed tracking focus can require more distance so the monitor remains sharp. The video defaults to 4000 µs and ISO 1000. Change these with `--video-exposure-us` and `--video-iso` if the monitor is too dark or clipped.

Each successful capture updates `artifacts/monitor-calibration/<session>/calibration.json`. It contains independent OpenCV camera matrices and distortion coefficients at native pixel resolution, reported Camera2 crop and focus, and the ideal undistorted video-to-still pixel mapping when both solutions are available. Raw captures, metadata and detected points are retained beside it. The still mode uses the largest safe JPEG selected by the phone helper, and the output records the actual dimensions and advertised JPEG sizes.

The default threshold is 0.5 px RMS per mode. Use `--photo-target` and `--video-target` to change it. The success check holds out each physical tripod position and requires all nine image regions, edge coverage, tilted views and stability of the undistortion map. A result from three positions is provisional. Additional patterns at a single position can improve coverage, while new tripod positions provide separate viewpoints. Run time depends on how many viewpoints and retries are needed.

### Desk space limits

Enter how far you can move from the first position, in centimeters. For example:

```sh
./tools/run_monitor_camera_calibration.sh --left-right-cm 15 20 --down-up-cm 0 0 --closer-back-cm 5 10
```

This allows 15 cm left, 20 cm right, 5 cm closer to the monitor and 10 cm farther away. The tripod stays at its starting height, but you can still tilt the phone. Leave out any pair you do not want to limit. The guide uses the first reliably tracked pose as the reference, so start where you measured your available space.
