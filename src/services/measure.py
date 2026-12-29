from utime import ticks_ms, ticks_diff
from helpers.angle_calculator import calculate_angle, spin_rate, spin_purity
from services.logging import log

_DRIFT_VEL_THRESHOLD = 0.10
_DRIFT_DEV_THRESHOLD = 0.4
_SPIKE_THRESHOLD     = 10.0
_SPIN_THRESHOLD      = 0.5     # rad/s, matches the old is_spinning() default
_SPIN_PURITY_THRESHOLD = 0.87  # cos(~29.5 deg); coin-spin axis within ~30 deg of n_stone
_ALPHA_FROZEN        = 0.995  # stationary device: heavy damping, but still
                               # absorbs a slow legitimate bias correction
_ALPHA_HOLD          = 1.0    # confirmed spin / settle hold: literal pin --
                               # the math guarantees the angle hasn't moved,
                               # so none of raw should blend in, not even 0.5%
_ALPHA_ACTIVE        = 0.70
_LOG_INTERVAL        = 150
_SETTLE_HOLD_MS      = 400    # hold the freeze this long after a spin ends --
                               # the BNO085's quaternion can still be re-
                               # converging even once the rotation itself stops


class MeasureService:
    def __init__(self, imu_service, calibration_service, config_service):
        self._imu         = imu_service
        self._calibration = calibration_service
        self._config      = config_service
        self._angle       = None
        self._prev_angle  = None
        self._last_log    = 0
        self._was_spinning = False
        self._spin_end_tick = None

    def update(self):
        raw = self._read_raw_angle()
        if raw is None:
            return False
        self._smooth(raw)
        self._log_periodically(raw)
        return True

    def _read_raw_angle(self):
        """Fresh gravity sample -> raw blade angle, or None if no new data / no calibration."""
        if not self._imu.update():
            return None
        if not self._calibration.has_stone():
            return None
        gravity = self._imu.get_gravity()
        return calculate_angle(gravity, self._calibration.n_stone)

    def _smooth(self, raw):
        if self._angle is None:
            self._angle = raw
            self._prev_angle = raw
            return
        spinning = self._is_spinning_on_stone()
        if spinning and not self._was_spinning:
            log("spin start: raw={:.2f} angle={:.2f}".format(raw, self._angle))
        elif self._was_spinning and not spinning:
            log("spin end: raw={:.2f} angle={:.2f}".format(raw, self._angle))
            self._spin_end_tick = ticks_ms()
        self._was_spinning = spinning
        holding = spinning or self._settling()
        self._snap_if_stopped(raw, holding)
        alpha = self._select_alpha(raw, holding)
        self._prev_angle = self._angle
        self._angle = alpha * self._angle + (1.0 - alpha) * raw

    def _settling(self):
        """True for a brief window after a spin ends, before trusting raw again."""
        return (self._spin_end_tick is not None
                and ticks_diff(ticks_ms(), self._spin_end_tick) < _SETTLE_HOLD_MS)

    def _snap_if_stopped(self, raw, holding):
        """If the filter is lost after a coin-spin (and its settle hold) has
        ended, snap to raw."""
        if not holding and abs(raw - self._angle) >= _SPIKE_THRESHOLD:
            self._angle = raw
            self._prev_angle = raw

    def _is_spinning_on_stone(self):
        """True only while rotation is both fast AND purely about the n_stone axis —
        the magnet's coin-spin. A fast rotation that also carries a large transverse
        component (blade-tilting, which necessarily rotates n_stone itself) does not
        count, however large its n_stone-axis projection happens to be."""
        gyro = self._imu.get_angular_velocity()
        axis = self._calibration.n_stone
        if spin_rate(gyro, axis) < _SPIN_THRESHOLD:
            return False
        return spin_purity(gyro, axis) >= _SPIN_PURITY_THRESHOLD

    def _select_alpha(self, raw, holding):
        """Pin the angle completely during a confirmed coin-spin, and for a
        brief settle hold after it ends: the invariance math guarantees it
        hasn't moved, so none of raw blends in, not even the stationary
        case's small damping leak. Otherwise track real deviations at the
        active rate; hold steady (with that small leak) when there's none."""
        if holding:
            return _ALPHA_HOLD
        smooth_vel = abs(self._angle - self._prev_angle)
        deviation  = abs(raw - self._angle)
        if deviation >= _SPIKE_THRESHOLD or smooth_vel >= _DRIFT_VEL_THRESHOLD or deviation >= _DRIFT_DEV_THRESHOLD:
            return _ALPHA_ACTIVE
        return _ALPHA_FROZEN

    def _log_periodically(self, raw):
        if ticks_diff(ticks_ms(), self._last_log) >= _LOG_INTERVAL:
            self._last_log = ticks_ms()
            gyro = self._imu.get_angular_velocity()
            axis = self._calibration.n_stone
            rate = spin_rate(gyro, axis)
            purity = spin_purity(gyro, axis)
            log("angle={:.2f} raw={:.2f} gyro=({:.2f},{:.2f},{:.2f}) rate={:.2f} purity={:.2f}".format(
                self.angle(), raw, gyro[0], gyro[1], gyro[2], rate, purity))

    def reset_angle(self):
        self._angle = None
        self._prev_angle = None

    def angle(self):
        return self._angle if self._angle is not None else 0.0

    def in_position(self):
        if self._angle is None:
            return False
        target = self._calibration.target_angle()
        if target is None:
            return False
        return abs(self._angle - target) <= self._config.deviation_threshold
