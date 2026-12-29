# Angle Measurement: Stone Levelling, Target Setting, and Math

This document explains how the device measures blade inclination, how calibration works, and what the math behind it is.

---

## The Problem

The sensor is attached to the blade with a magnet. The magnet lets the sensor spin freely on the blade face. It can rotate like a dial stuck to the surface. When this happens, a naive single-axis reading (e.g. `arcsin(gx)`, which measures only the X-component of gravity) changes even though the blade angle has not changed.

The goal is a reading that reports the true inclination of the surface the sensor rests on, regardless of how the sensor has spun on that surface.

---

## The IMU and Gravity

The BNO085 outputs a **game rotation vector** — a quaternion `q = (w, x, y, z)` that describes the sensor's current orientation relative to a reference frame. The reference frame is always aligned with gravity: the accelerometer and gyroscope fuse to track tilt accurately, and only heading drifts, since there's no magnetometer. The driver (`drivers/bno085.py`) exposes this quaternion as-is via `IMU.get_quaternion()`.

`helpers/angle_calculator.py: quaternion_to_gravity` derives the gravity unit vector in the sensor's **body frame** analytically from the quaternion. `ImuService.get_gravity()` wraps that conversion for the rest of the app:

```
gx =  2(wy − xz)
gy = −2(yz + xw)
gz =  2(x² + y²) − 1
```

This vector `(gx, gy, gz)` points in the direction of gravity as seen from inside the sensor housing. It has magnitude 1. It is the foundation of all angle calculations.

> **Why not read the accelerometer directly?** The quaternion-derived gravity is already filtered and fused with the gyroscope, giving a stable, low-noise result. The raw accelerometer also captures vibration and movement, which would make the display jitter during sharpening strokes.

---

## Angle Calculation

`helpers/angle_calculator.py: calculate_angle` computes the angle between the blade and the stone:

```
raw   = atan2( |g × n_stone|, dot(g, n_stone) ) × 180/π
angle = 180 − raw   if raw > 90°
        raw          otherwise
```

where `g` is the current gravity unit vector and `n_stone` is the saved stone normal (see below).

### Why this gives inclination

`dot(g, n_stone)` is the cosine of the angle between the current gravity direction and the "blade-flat-on-stone" reference, and `|g × n_stone|` is the sine of that same angle. `atan2(sin, cos)` recovers the angle directly. When the blade is flat on the stone, `g` and `n_stone` are parallel: the cross product vanishes, the dot product is 1, and `atan2(0, 1) = 0°`. When the blade is lifted by 15°, `atan2` returns 15°.

### Why `atan2`, not `arccos`

An earlier version of this calculation took `arccos(dot(g, n_stone))` directly. That form needs the dot product clamped to `[−1, 1]` first, since floating-point rounding can push it slightly outside that range and `arccos` has no defined result outside it. The `atan2(cross, dot)` form has no such domain restriction. It accepts any pair of finite inputs, so no clamping step is needed.

### The fold-back

If the blade is tilted more than 90° (e.g. vertical or inverted), `atan2` would return a value between 90° and 180°. The firmware folds these back with `180 − raw` so the displayed angle is always in [0°, 90°] and physically means "degrees of lift from the stone surface."

### Why this is invariant to sensor spin

When the sensor spins on the blade face, it rotates around the blade's surface normal in world space. Because `n_stone` was captured with the blade on the stone, it aligns with that axis. Spinning around `n_stone` changes neither the projection of `g` onto `n_stone` (the dot product) nor the magnitude of the component of `g` perpendicular to `n_stone` (the cross-product magnitude):

```
dot( R(n_stone, θ) · g,  n_stone )    = dot( g, n_stone )     for any θ
| R(n_stone, θ) · g  ×  n_stone |     = | g × n_stone |       for any θ
```

So the reading is stable regardless of sensor spin. Compare this to a naive single-axis reading like `arcsin(gx)`, which uses only one component. Spinning freely redistributes weight among `gx`, `gy`, `gz` and changes that reading.

This invariance is exact in theory, but during a fast physical spin the BNO085's quaternion can drift transiently before the sensor fusion settles. This causes momentary spikes in the raw reading even though the true angle hasn't changed. The smoothing filter handles this — see [Coin-spin transient handling](#coin-spin-transient-handling) below.

---

## Calibration: Stone Levelling

Before any angle can be shown, the device must know what "flat on the stone" looks like. This is the **stone calibration** step (`n_stone`).

**How it works** (`states/settings_handlers/surface_level_handler.py: _capture`):

1. User lays the blade flat on the stone and confirms.
2. The firmware waits a configurable settle delay (default 5 s, from `capture_delay_sec` in `config.txt`).
3. It then collects 20 gravity samples 50 ms apart, averages them, and normalizes the result.
4. The normalized vector is saved as `n_stone` to persistent storage.

```
n_stone = normalize( mean(g_1, g_2, …, g_20) )
```

After this, `calculate_angle(n_stone, n_stone) = 0°` when the blade is flat on the stone by construction, because the cross product of a vector with itself is zero and the dot product is 1.

---

## Target Angle

Once the stone normal is known, the user sets a **target angle** — the desired sharpening angle. There are two ways:

### Preset

Selecting a preset from the angle menu calls `set_target_angle(angle)` directly with a stored degree value. No vector is captured; `n_target` is left unset. The device simply knows "alert when `angle()` is within `deviation_threshold` of this number."

### Custom capture

Selecting "Custom" uses the same `SurfaceLevelHandler` capture process as stone levelling, but saves the result as `n_target`:

```
n_target = normalize( mean(g_1, …, g_20) )
target_angle = calculate_angle(n_target, n_stone)
```

`target_angle` is computed once at save time and stored (`services/calibration.py: set_target`). During measurement, only `target_angle` is used — `n_target` is retained for reference but not recalculated each frame.

---

## Measurement and Smoothing

Each update cycle (`services/measure.py: MeasureService.update`):

1. Get the current gravity vector `g` from the IMU.
2. Compute `raw = calculate_angle(g, n_stone)` (`_read_raw_angle`).
3. Pass through the **smoothing filter** (`_smooth`).
4. Expose as `angle()`.

### Smoothing filter

The filter is an exponential moving average (EMA) with three alpha values:

| Condition | Alpha | Effect |
|-----------|-------|--------|
| Spinning, or within the settle hold after a spin ends | 1.0 | Pin exactly — none of `raw` blends in, not even a trickle |
| Spike (deviation ≥ 10°), moving (vel ≥ 0.10°/frame), or deviation ≥ 0.4° | 0.70 | Light smoothing — follow the blade |
| Still | 0.995 | Heavy smoothing — freeze the display, but still absorb a slow legitimate bias correction |

```
angle_new = α × angle_old + (1 − α) × raw
```

**Spin detection** (`measure.py: _is_spinning_on_stone`, using `spin_rate()` and `spin_purity()` from `helpers/angle_calculator.py`): the device projects the gyro vector onto the `n_stone` axis, `spin_rate(gyro, n_stone) = |dot(gyro, n_stone)|`, and gates on two conditions together, not one. First, that projection must be fast: ≥ 0.5 rad/s (≈29°/s). Second, it must be *pure*: `spin_purity(gyro, n_stone) = |dot(gyro, n_stone)| / |gyro|` must be ≥ 0.87 (within ≈30° of the axis). A real coin-spin is mechanically constrained to rotate about the magnet's mounting normal, so its axis sits close to `n_stone` by construction — both conditions hold. Blade-tilting rotates `n_stone` itself, which a rotation can only do if its axis is *not* parallel to `n_stone`; that keeps a tilt's purity low even on strokes whose axial projection alone happens to cross the 0.5 rad/s bar. Only rotation that is both fast and purely axial counts as spinning.

### Coin-spin transient handling

The sensor is magnetically attached and can be accidentally spun like a coin while the blade angle stays constant. Mathematically the reading should be unchanged (see spin invariance above), but in practice the BNO085's quaternion drifts during a fast rotation before sensor fusion re-settles — producing a spike in `raw` that can last well past the rotation itself. The drift isn't always big enough to count as a single ≥ 10° spike either: it can accumulate gradually, a fraction of a degree per tick, which a deviation-only freeze would read as ordinary blade movement and track.

The filter handles this in two stages (`measure.py: _smooth`, `_select_alpha`, `_settling`):

**Stage 1 — pin exactly throughout the spin:**
While `_is_spinning_on_stone()` is True, alpha is unconditionally 1.0 — not gated on how large the deviation is, and not the stationary case's 0.995 either. 0.995 still blends in 0.5% of `raw` every tick; negligible for a brief spin, but a long or fast one eventually catches most of the way up to whatever `raw` is reading, the same leak just slower. A confirmed coin-spin's angle is mathematically invariant, so there's no reason to let any of `raw` in at all, however gradual the drift.

**Stage 2 — settle hold after the spin stops:**
When the coin-spin ends (`_is_spinning_on_stone()` returns False — the rotation drops below 0.5 rad/s along `n_stone`, or stays fast but is no longer purely axial), the freeze continues for a further `_SETTLE_HOLD_MS` (400 ms) before the filter trusts `raw` again:

```python
holding = spinning or self._settling()  # self._settling(): still within 400ms of spin end
```

Only once the hold has elapsed does the filter resume normal tracking — and only then can `_snap_if_stopped` jump straight to `raw` on a still-large (≥ 10°) deviation, rather than converging over many EMA cycles. The hold exists because the quaternion can still be re-converging for a short window *after* the rotation itself has already stopped, not only during it.

---

## In-Position Detection

```python
in_position = abs(angle() - target_angle) <= deviation_threshold
```

`deviation_threshold` is a user-configurable tolerance (0–4°, default adjustable in settings). When `in_position` is True, the display inverts as a visual alert.

---

## No Stone Calibration

If `n_stone` has never been saved, `measure.update()` returns `False` and the display shows "No calibration" with a prompt to run stone levelling. There is no fallback angle calculation.

---

## Session Flow

1. **Stone levelling** (once per sensor placement) — capture `n_stone` with blade flat on stone.
2. **Target selection** — pick a preset angle, or capture a custom `n_target` with blade at the desired sharpening angle.
3. **Measuring** — `calculate_angle(g, n_stone)` updates each cycle. Display inverts when within `deviation_threshold` of `target_angle`.

Changing the target mid-session does not affect stone calibration. Stone calibration persists across power cycles (stored in `data.txt`).

---

## Summary

| Step | What is saved | How |
|------|--------------|-----|
| Stone levelling | `n_stone = normalize(mean(g × 20))` | 20-sample average, normalized |
| Preset target | `target_angle` (degrees) | Set directly from preset list |
| Custom target | `n_target`, `target_angle = calculate_angle(n_target, n_stone)` | Same capture process as stone levelling |
| Measurement | — | `calculate_angle(g, n_stone)` → EMA filter → display |
| In-position | — | `\|angle() − target_angle\| ≤ deviation_threshold` |
