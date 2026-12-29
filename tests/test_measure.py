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

import services.measure as measure_module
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


def test_sub_spike_drift_during_a_real_spin_does_not_leak_through():
    """A confirmed coin-spin (fast, pure rotation about n_stone) can leave the
    quaternion's gravity estimate a few degrees off the true angle without ever
    producing a single tick that deviates by the full 10 deg spike threshold --
    the drift can accumulate gradually, tick by tick. Each such tick must still
    be frozen, not tracked, or the display gains angle over the course of a
    real-world spin even though no individual sample looked like a spike."""
    measure, imu = _measure()

    imu.gravity = _gravity_for_angle(40.0)
    measure.update()

    imu.gyro = (0.0, 0.0, 0.6)  # fast, pure spin about n_stone throughout
    for drift in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
        imu.gravity = _gravity_for_angle(40.0 + drift)
        measure.update()

    assert abs(measure.angle() - 40.0) <= 0.5, (
        "filter drifted to {:.2f} from gradual sub-spike movement during a "
        "confirmed pure spin".format(measure.angle())
    )


def test_confirmed_spin_is_pinned_exactly_not_just_heavily_damped():
    """A 0.995 alpha still blends in 0.5% of raw on every tick -- negligible
    for a brief spin, but a long or very fast one eventually catches up to
    whatever raw is reading, the same gradual-leak failure mode as an
    undamped filter, just slower. Since a confirmed coin-spin's angle is
    mathematically invariant, there is no reason to let any of raw in at
    all: the pin must be exact, holding even across a long spin with a
    large, sustained raw deviation."""
    measure, imu = _measure()

    imu.gravity = _gravity_for_angle(40.0)
    measure.update()

    imu.gyro = (0.0, 0.0, 0.6)  # fast, pure spin about n_stone throughout
    imu.gravity = _gravity_for_angle(55.0)  # large, sustained raw deviation
    for _ in range(200):
        measure.update()

    assert measure.angle() == 40.0, (
        "filter leaked to {:.4f} over a long spin -- the pin isn't exact".format(measure.angle())
    )


def test_settle_hold_outlasts_a_spin_that_just_stopped():
    """The BNO085's quaternion can still be re-converging for a short window
    after the rotation itself has already stopped -- not just during it. A
    deviation that shows up the instant a spin ends must still be held, not
    tracked, until the settle hold (_SETTLE_HOLD_MS) elapses."""
    now = [0]
    measure_module.ticks_ms = lambda: now[0]
    measure_module.ticks_diff = lambda a, b: a - b
    try:
        measure, imu = _measure()

        imu.gravity = _gravity_for_angle(40.0)
        measure.update()  # seed at 40 deg

        imu.gyro = (0.0, 0.0, 0.6)  # pure spin about n_stone
        measure.update()  # spin start

        imu.gyro = (0.0, 0.0, 0.0)  # spin just stopped
        imu.gravity = _gravity_for_angle(42.0)  # still-settling residual
        measure.update()  # spin end logged here; settle hold begins

        assert abs(measure.angle() - 40.0) <= 0.5, (
            "filter tracked {:.2f} the instant the spin stopped, before the "
            "settle hold could do anything".format(measure.angle())
        )

        now[0] += measure_module._SETTLE_HOLD_MS + 50  # hold has now elapsed
        imu.gravity = _gravity_for_angle(42.0)  # residual has decayed no further
        for _ in range(10):
            measure.update()

        assert abs(measure.angle() - 42.0) <= 0.5, (
            "filter stayed frozen at {:.2f} long after the settle hold "
            "elapsed, instead of resuming tracking".format(measure.angle())
        )
    finally:
        measure_module.ticks_ms = _utime.ticks_ms
        measure_module.ticks_diff = _utime.ticks_diff


def test_stationary_device_does_not_oscillate():
    """No real motion: filter should sit still, not hunt on gyro noise."""
    measure, imu = _measure()

    imu.gravity = _gravity_for_angle(15.0)
    measure.update()

    for _ in range(10):
        imu.gyro = (0.01, 0.0, 0.01)  # sensor noise floor, well under any threshold
        measure.update()

    assert abs(measure.angle() - 15.0) <= 0.5
