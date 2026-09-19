import math
import sys
import types

# Stub utime so MeasureService (which only needs ticks_ms/ticks_diff) loads under CPython.
# Reuse the module object test_logging.py may have already installed (setdefault there
# only defines ticks_ms) instead of setdefault-ing our own, so running the full suite in
# one process doesn't leave ticks_diff missing depending on file collection order.
_utime = sys.modules.setdefault('utime', types.ModuleType('utime'))
_utime.ticks_ms = lambda: 0
_utime.ticks_diff = lambda a, b: a - b

sys.path.insert(0, 'src')

from services.measure import MeasureService


def _gravity_for_angle(deg):
    """Gravity unit vector tilted `deg` from n_stone=(0,0,1), in the x-z plane."""
    rad = math.radians(deg)
    return (math.sin(rad), 0.0, math.cos(rad))


class _FakeImu:
    def __init__(self):
        self.gravity = _gravity_for_angle(0.0)
        self.gyro = (0.0, 0.0, 0.0)

    def update(self):
        return True

    def get_gravity(self):
        return self.gravity

    def get_angular_velocity(self):
        return self.gyro


class _FakeCalibration:
    n_stone = (0.0, 0.0, 1.0)

    def has_stone(self):
        return True

    def target_angle(self):
        return None


class _FakeConfig:
    deviation_threshold = 2.0


def _measure():
    imu = _FakeImu()
    return MeasureService(imu, _FakeCalibration(), _FakeConfig()), imu


def test_real_tilt_is_not_mistaken_for_a_coin_spin():
    """A real blade-tilt has a large *transverse* gyro component, because tilting
    changes the direction of the blade's normal itself. A coin-spin rotates purely
    about n_stone. Ordinary hand motion re-angling the blade isn't perfectly
    isolated, so it often also has some projection onto n_stone -- but the filter
    must still track it within a handful of ticks, not misclassify it as a spin
    artifact and sit frozen near the old value."""
    measure, imu = _measure()

    imu.gravity = _gravity_for_angle(10.0)
    measure.update()  # seed the filter at 10 deg

    imu.gravity = _gravity_for_angle(25.0)
    # Mostly-transverse rotation: real tilting, with a modest incidental
    # component landing on the stone axis (0.6 rad/s along z, 0.6 transverse).
    imu.gyro = (0.6, 0.0, 0.6)
    for _ in range(15):
        measure.update()

    assert abs(measure.angle() - 25.0) <= 2.0, (
        "reading stuck at {:.2f}, true angle is 25.0 -- real tilting motion was "
        "misclassified as a coin-spin artifact".format(measure.angle())
    )


def test_genuine_coin_spin_still_suppresses_the_transient_spike():
    """A true coin-spin is *pure* rotation about n_stone -- no transverse
    component. The transient quaternion-drift spike it causes must still be
    suppressed; this is what the freeze/snap machinery exists for."""
    measure, imu = _measure()

    imu.gravity = _gravity_for_angle(10.0)
    measure.update()

    imu.gyro = (0.0, 0.0, 0.6)          # pure spin about n_stone
    imu.gravity = _gravity_for_angle(30.0)  # spurious spike from quaternion drift
    measure.update()

    assert abs(measure.angle() - 10.0) <= 1.0, (
        "filter jumped to {:.2f} on a transient spin-induced spike".format(measure.angle())
    )


def test_stationary_device_does_not_oscillate():
    """No real motion: filter should sit still, not hunt on gyro noise."""
    measure, imu = _measure()

    imu.gravity = _gravity_for_angle(15.0)
    measure.update()

    for _ in range(10):
        imu.gyro = (0.01, 0.0, 0.01)  # sensor noise floor, well under any threshold
        measure.update()

    assert abs(measure.angle() - 15.0) <= 0.5
