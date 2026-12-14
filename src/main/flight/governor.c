/*
 * This file is part of Rotorflight.
 *
 * Rotorflight is free software. You can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * Rotorflight is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
 * See the GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this software. If not, see <https://www.gnu.org/licenses/>.
 */

#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <math.h>

#include "platform.h"

#include "build/build_config.h"
#include "build/debug.h"

#include "common/filter.h"
#include "common/maths.h"

#include "config/feature.h"
#include "config/config.h"

#include "drivers/time.h"

#include "fc/runtime_config.h"
#include "fc/rc_controls.h"
#include "fc/rc.h"

#include "sensors/battery.h"
#include "sensors/gyro.h"

#include "rx/rx.h"

#include "flight/governor.h"
#include "flight/mixer.h"
#include "flight/pid.h"


// Headspeed quality levels
#define GOV_HS_DETECT_DELAY             200
#define GOV_HS_DETECT_RATIO             0.05f

// RPM fault confirmation delay
// A single bad RPM sample is a sensor glitch, not a reason to touch the throttle.
// Faults are only accepted after they have been present continuously for this long.
#define GOV_HS_FAULT_DELAY              100

// RPM glitch ratio
// The plausibility window follows the *actual* headspeed, not the configured one,
// so it stays meaningful while the rotor is accelerating or drooping. The floor
// keeps the window wide enough that a genuine fast transient is never rejected.
#define GOV_HS_GLITCH_DELTA             0.25f
#define GOV_HS_GLITCH_LIMIT             2.0f
#define GOV_HS_GLITCH_MIN               0.10f

// Headspeed ratio above which the estimate counts as "on the target".
// Below it the governor is still spinning up: an upward step there is a real
// spin-up far more often than it is sensor noise (the rpm sensor reads zero
// below its minimum frequency, then jumps straight to the true speed), so the
// plausibility gate must debounce and then follow instead of freezing forever.
#define GOV_HS_TRACKING_RATIO           0.90f

// Lost headspeed levels
#define GOV_HS_INVALID_RATIO            0.01f
#define GOV_HS_INVALID_THROTTLE         0.10f

// Fallback admission
// Losing the RPM reading is not by itself a reason to abandon closed loop
// control: the raw sample can be garbage while the machine is perfectly fine.
// Fallback is only entered once the *filtered estimate* has actually collapsed,
// which is what a dead sensor or a stopped rotor looks like.
#define GOV_HS_FALLBACK_MIN_RATIO       0.50f

// Headspeed recovery
// Resume PID control without a rampup if the headspeed is this close to target.
#define GOV_HS_RESUME_RATIO             0.95f

// Maximum throttle step when entering the recovery state
#define GOV_RECOVERY_MAX_STEP           0.05f

// Spoolup shaping
// The bottom of the throttle range is crossed at a reduced rate. This is where
// the motor accelerates hardest and where the tail rotor has the least
// authority, and on ESCs without a current limited soft start it is also where
// the start-up itself happens.
#define GOV_SPOOLUP_SLOW_LIMIT          0.15f
#define GOV_SPOOLUP_SLOW_RATIO          0.25f

// Spool-up feed-forward margin.
// The spool-up ramp is open loop, so the throttle it aims at is the only thing
// that bounds the rotor. Aiming at the pilot's input throttle (normally 100%)
// means a spin-up whose rpm estimate has gone stale keeps opening the throttle
// with nothing to stop it - on 2026-11-07 the estimate stuck at 59 rpm while the
// head passed 2425 rpm against a 1150 target. Aiming at the steady-state
// throttle for the requested headspeed instead is bounded by the motor
// constant, not by the sensor: if the estimate never comes back the rotor still
// settles at the target, and this margin only defines the worst case overspeed.
#define GOV_SPOOLUP_FF_MARGIN           1.10f

// Recovery feed-forward margin. A recovery has to regain speed quickly, so it
// gets more headroom than the spool-up, but it is still bounded by the motor
// model rather than by the rpm estimate, and the independent overspeed trip
// above covers what the bound cannot.
#define GOV_RECOVERY_FF_MARGIN          1.20f

// Nominal battery cell voltage
#define GOV_NOMINAL_CELL_VOLTAGE        3.70f

// Motor constant K filter
#define GOV_RPM_K_CUTOFF                0.05f


//// Internal Data

typedef struct {

    // Governor type
    govMode_e       govMode;

    // Throttle channel type
    govThrottle_e   throttleType;

    // Governor features
    bool            useFallbackPrecomp;
    bool            useHsAdjustment;
    bool            usePidSpoolup;
    bool            useVoltageComp;
    bool            useDynMinThrottle;
    bool            useElectricMotor;
    bool            useTorqueAssist;
    bool            useAutorotation;

    // State machine
    govState_e      state;
    timeMs_t        stateEntryTime;

    // State reset requested
    bool            stateResetReq;

    // Headspeed PID spoolup active
    bool            pidSpoolupActive;

    // Bypass throttle level reached
    bool            bypassActive;

    // Output throttle
    float           throttleOutput;

    // Slew control memory
    float           throttleSlew;

    // Input throttle
    float           throttleInput;
    bool            throttleInputOff;

    // Fallback throttle reduction
    float           fallbackRatio;

    // Collective-to-throttle curve points
    float           throttleCurve[GOV_THROTTLE_CURVE_POINTS];

    // Absolute maximum throttle output
    float           maxThrottle;

    // Idle throttle level
    float           idleThrottle;

    // Autorotation throttle level
    float           autoThrottle;

    // Handover level
    float           handoverThrottle;

    // Startup/spoolup throttle levels
    float           minSpoolupThrottle;
    float           maxSpoolupThrottle;

    // Governor active throttle limits
    float           minActiveThrottle;

    // Current headspeed
    float           currentHeadSpeed;

    // Headspeed config
    float           fullHeadSpeed;
    float           targetHeadSpeed;
    float           requestedHeadSpeed;

    // Proportial headspeeds
    float           requestRatio;
    float           fullHeadSpeedRatio;

    // Main gear ratio (motor/head)
    float           mainGearRatio;

    // RPM Signal Flags
    bool            motorRPMGood;
    bool            motorRPMLoss;       // Confirmed loss of rotation
    bool            motorRPMNoise;      // Confirmed implausible RPM reading
    bool            motorRPMLatch;      // RPM has been valid since the motor was last stopped

    // RPM filter & detection
    filter_t        motorRPMFilter;
    float           motorRPMGlitchDelta;
    float           motorRPMGlitchLimit;
    float           motorRPMGlitchMin;      // Absolute floor of the plausibility window
    uint32_t        motorRPMGlitchHoldTime; // How long the estimate has been frozen
    uint32_t        motorRPMDetectTime;
    uint32_t        motorRPMLossTime;
    uint32_t        motorRPMNoiseTime;

    // RPM constant (approx HS at full throttle)
    float           motorRPMK;
    ewma1Filter_t   motorRPMKFilter;

    // Pack independent motor constant: headspeed / (throttle * battery volts).
    //
    // motorRPMK above is not usable for anything that has to hold across packs:
    // it halves when the pack voltage halves (measured on one airframe: 3282 on
    // 14S, 1613 on 7S - a ratio of 2.035 against a voltage ratio of 2.00), which
    // is fine for its original use but would make a throttle bound either stop
    // the rotor reaching its target or stop protecting it at all. Dividing by
    // the measured pack voltage removes that: the same airframe measures 60.7
    // and 59.7 rpm per (throttle * volt) on those two packs.
    float           motorRPMKV;
    ewma1Filter_t   motorRPMKVFilter;

    // Battery voltage
    float           motorVoltage;
    filter_t        motorVoltageFilter;

    // Nominal battery voltage
    float           nominalVoltage;

    // Voltage compensation gain
    float           voltageCompGain;

    // Dynamic min throttle limit
    float           dynMinThrottle;

    // PID terms
    float           P;
    float           I;
    float           C;
    float           D;
    float           F;
    float           pidSum;

    // Differentiator with bandwidth limiter
    difFilter_t     differentiator;

    // PID Gains
    float           K;
    float           Kp;
    float           Ki;
    float           Kd;
    float           Kf;

    // PID Limits
    float           maxP;
    float           minP;
    float           maxI;
    float           minI;
    float           maxD;
    float           minD;
    float           minF;
    float           maxF;

    // Feedforward
    float           yawWeight;
    float           cyclicWeight;
    float           collectiveWeight;
    uint            collectiveCurve;
    filter_t        precompFilter;

    // Tail Torque Assist
    float           ttaAdd;
    float           ttaGain;
    float           ttaLimit;
    filter_t        ttaFilter;

    // Timeouts
    long            throttleHoldTimeout;
    long            autorotationTimeout;

    // Throttle change rates
    float           throttleStartupRate;
    float           throttleSpoolupRate;
    float           throttleRecoveryRate;
    float           throttleTrackingRate;
    float           throttleSpooldownRate;

} govData_t;

static FAST_DATA_ZERO_INIT govData_t gov;


//// Prototypes

static void govInitTTA(const pidProfile_t *pidProfile);
static void govThrottleBypass(const float *throttleCurve, float minThrottle, float maxThrottle, float maxRate);


//// Access functions

int getGovernorState(void)
{
    return gov.state;
}

float getGovernorOutput(void)
{
    return gov.throttleOutput;
}

float getTTAIncrease(void)
{
    return gov.ttaAdd;
}

void getGovernorLogData(govLogData_t *data)
{
    if (data) {
        data->targetHS = gov.targetHeadSpeed;
        data->requestHS = gov.requestedHeadSpeed;
        data->pidTerms[0] = gov.P * 1000;
        data->pidTerms[1] = gov.I * 1000;
        data->pidTerms[2] = gov.D * 1000;
        data->pidTerms[3] = gov.F * 1000;
        data->pidSum = gov.pidSum * 1000;
    }
}

float getFullHeadSpeedRatio(void)
{
    if (gov.govMode > GOV_MODE_DIRECT) {
        switch (gov.state)
        {
            case GOV_STATE_ACTIVE:
            case GOV_STATE_RECOVERY:
            case GOV_STATE_SPOOLUP:
            case GOV_STATE_THROTTLE_HOLD:
            case GOV_STATE_FALLBACK:
            case GOV_STATE_AUTOROTATION:
            case GOV_STATE_BAILOUT:
                return gov.fullHeadSpeedRatio;

            default:
                return 1.0f;
        }
    }

    return 1.0f;
}

float getSpoolUpRatio(void)
{
    if (!ARMING_FLAG(ARMED))
        return 0;

    if (gov.govMode > GOV_MODE_LIMIT) {
        switch (gov.state)
        {
            case GOV_STATE_THROTTLE_OFF:
            case GOV_STATE_THROTTLE_HOLD:
            case GOV_STATE_THROTTLE_IDLE:
            case GOV_STATE_AUTOROTATION:
                return 0;

            case GOV_STATE_ACTIVE:
            case GOV_STATE_FALLBACK:
            case GOV_STATE_BYPASS:
                return 1.0f;

            case GOV_STATE_SPOOLUP:
            case GOV_STATE_BAILOUT:
            case GOV_STATE_RECOVERY:
                return gov.requestRatio;
        }
        return 0;
    }
    else {
        return 1.0f;
    }

    return 0;
}

bool isSpooledUp(void)
{
    if (!ARMING_FLAG(ARMED))
        return false;

    if (gov.govMode > GOV_MODE_LIMIT) {
        switch (gov.state)
        {
            case GOV_STATE_ACTIVE:
            case GOV_STATE_AUTOROTATION:
            case GOV_STATE_BAILOUT:
            case GOV_STATE_BYPASS:
                return true;

            case GOV_STATE_SPOOLUP:
            case GOV_STATE_RECOVERY:
            case GOV_STATE_FALLBACK:
                return (gov.throttleOutput > 0.333f);

            case GOV_STATE_THROTTLE_OFF:
            case GOV_STATE_THROTTLE_HOLD:
            case GOV_STATE_THROTTLE_IDLE:
                return false;
        }
        return false;
    }
    else {
        return (gov.throttleOutput > 0.333f);
    }

    return false;
}


//// Internal functions

static void govDebugUpdate(void)
{
    DEBUG(GOVERNOR, 0, gov.requestedHeadSpeed);
    DEBUG(GOVERNOR, 1, gov.targetHeadSpeed);
    DEBUG(GOVERNOR, 2, gov.currentHeadSpeed);
    DEBUG(GOVERNOR, 3, gov.pidSum * 1000);
    DEBUG(GOVERNOR, 4, gov.P * 1000);
    DEBUG(GOVERNOR, 5, gov.I * 1000);
    DEBUG(GOVERNOR, 6, gov.D * 1000);
    DEBUG(GOVERNOR, 7, gov.F * 1000);
}

static inline bool isGovBypass(void)
{
    return IS_RC_MODE_ACTIVE(BOXGOVBYPASS) && gov.throttleInput > gov.handoverThrottle;
}

static inline bool isGovSuspend(void)
{
    return IS_RC_MODE_ACTIVE(BOXGOVSUSPEND);
}

static inline bool isForcedFallback(void)
{
    return IS_RC_MODE_ACTIVE(BOXGOVFALLBACK);
}

static inline bool isAutorotation(void)
{
    return gov.useAutorotation && gov.throttleInput >= gov.autoThrottle;
}

// Fallback admission test.
//
// The old check was "the RPM is not good any more", which a single burst of
// spurious sensor pulses could satisfy. Two things have to be true for giving up
// on the closed loop to be the lesser evil:
//
//   1. There is still a throttle to regulate - if the pilot wants the motor off
//      the state machine goes to hold instead, and that path is unaffected.
//   2. The filtered estimate has genuinely collapsed. While it is still credible
//      the suspect is the raw sample, not the machine, and the right response is
//      to keep governing on the estimate rather than to stop regulating.
static bool govAllowFallback(void)
{
    // An explicit request from the transmitter is always honoured. This used to
    // arrive through the noise flag, so without this the switch would stop
    // working.
    if (isForcedFallback())
        return true;

    if (gov.throttleInputOff || gov.throttleInput < gov.handoverThrottle)
        return false;

    return gov.fullHeadSpeedRatio < GOV_HS_FALLBACK_MIN_RATIO;
}

static void govChangeState(govState_e newState)
{
    if (gov.state != newState) {
        gov.state = newState;
        gov.stateEntryTime = millis();
        gov.stateResetReq = true;
        gov.pidSpoolupActive = false;
        gov.bypassActive = false;

        // The motor is stopped, so the headspeed has to be verified again
        // before the governor can trust it.
        if (newState == GOV_STATE_THROTTLE_OFF || newState == GOV_STATE_THROTTLE_IDLE)
            gov.motorRPMLatch = false;
    }
}

static long govStateTime(void)
{
    return cmp32(millis(),gov.stateEntryTime);
}


#define CURVE_BINS          (GOV_THROTTLE_CURVE_POINTS - 1)
#define CURVE_SCALE         (CURVE_BINS / 2)
#define CURVE_INDEX         (CURVE_BINS - 1)

static float govGetMappedThrottle(const float * throttleCurve, float minThrottle, float maxThrottle)
{
    const float x = (getRcDeflection(COLLECTIVE) + 1.0f) * CURVE_SCALE;

    const int index = constrain(x, 0, CURVE_INDEX);

    const float a = throttleCurve[index + 0];
    const float b = throttleCurve[index + 1];

    const float y = a + (x - index) * (b - a);

    return constrainf(y, minThrottle, maxThrottle);
}

static void govGetInputThrottle(void)
{
    gov.throttleInput = getThrottle();
    gov.throttleInputOff = isThrottleOff();

    switch (gov.throttleType)
    {
        case GOV_THROTTLE_NORMAL:
            // Throttle used as-is
            break;

        case GOV_THROTTLE_SWITCH:
            if (!gov.throttleInputOff) {
                if (gov.throttleInput > gov.handoverThrottle) {
                    gov.requestedHeadSpeed = fmaxf(gov.throttleInput * gov.fullHeadSpeed, 100);
                    gov.throttleInput = 1;
                }
            }
            break;

        case GOV_THROTTLE_FUNCTION:
            if (!gov.throttleInputOff) {
                if (gov.throttleInput < 0.333f) {
                    gov.throttleInput = gov.idleThrottle;
                }
                else if (gov.throttleInput < 0.666f) {
                    gov.throttleInput = gov.autoThrottle;
                }
                else {
                    gov.throttleInput = gov.maxThrottle;
                }
            }
            break;
    }
}

static inline float precompCurve(float angle, uint8_t curve)
{
    return pow_approx(fabsf(angle), curve / 10.0f);
}

static float govCalcFeedforward(void)
{
    // Collective deflection
    const float collectiveFF = gov.collectiveWeight * precompCurve(getCollectiveDeflectionAbs(), gov.collectiveCurve);

    // Cyclic deflection
    const float cyclicFF = gov.cyclicWeight * getCyclicDeflection();

    // Yaw deflection
    const float yawFF = gov.yawWeight * getYawDeflectionAbs();

    // Total feedforward
    float totalFF = gov.K * gov.Kf * (collectiveFF + cyclicFF + yawFF);

    // Filtered value
    totalFF = filterApply(&gov.precompFilter, totalFF);

    return totalFF;
}

static float govCalcVoltCompGain(void)
{
    float gain = 1;

    if (gov.useVoltageComp) {
        const float Vnom = getBatteryCellCount() * GOV_NOMINAL_CELL_VOLTAGE;
        const float Vbat = getBatteryVoltageMeter()->sample * 0.001f;

        if (Vnom > 2.0f && Vbat > 2.0f) {
            gov.motorVoltage = filterApply(&gov.motorVoltageFilter, Vbat);
            gov.nominalVoltage = Vnom;
            if (gov.motorVoltage > 1.0f)
                gain = constrainf(gov.nominalVoltage / gov.motorVoltage, 0.80f, 1.2f);
        }

        DEBUG(GOV_MOTOR, 5, gain * 1000);
    }

    return gain;
}

static float govCalcTTA(void)
{
    float ttaAdd = 0;

    if (gov.useTorqueAssist) {
        float YAW = mixerGetInput(MIXER_IN_STABILIZED_YAW);
        float TTA = filterApply(&gov.ttaFilter, YAW) * getSpoolUpRatio() * gov.ttaGain;
        float headroom = 0;

        if (gov.govMode == GOV_MODE_DIRECT)
            headroom = gov.ttaLimit;
        else // GOV_MODE_ELECTRIC
            headroom = 2 * fmaxf(1.0f + gov.ttaLimit - gov.fullHeadSpeedRatio, 0);

        ttaAdd = constrainf(TTA, 0, headroom);

        DEBUG(TTA, 0, YAW * 1000);
        DEBUG(TTA, 1, TTA * 1000);
        DEBUG(TTA, 2, headroom * 1000);
        DEBUG(TTA, 3, ttaAdd * 1000);
    }

    return ttaAdd;
}

static float govCalcDynMinThrottle(float minThrottle)
{
    if (gov.useDynMinThrottle) {
        if (gov.motorRPMGood && gov.motorRPMK > gov.fullHeadSpeed) {
            const float throttleEst = gov.targetHeadSpeed / gov.motorRPMK;
            minThrottle = fmaxf(minThrottle, throttleEst * gov.dynMinThrottle);
            DEBUG(GOV_MOTOR, 2, throttleEst);
            DEBUG(GOV_MOTOR, 3, minThrottle);
        }
    }

    return minThrottle;
}

static void govMotorConstantUpdate(void)
{
    if (gov.useElectricMotor) {
        if (gov.motorRPMGood && gov.throttleOutput > 0.20f && gov.fullHeadSpeedRatio > 0.20f) {
            const float RPMK = gov.currentHeadSpeed / gov.throttleOutput;
            gov.motorRPMK = ewma1FilterApply(&gov.motorRPMKFilter, RPMK);
            DEBUG(GOV_MOTOR, 0, RPMK);
            DEBUG(GOV_MOTOR, 1, gov.motorRPMK);

            // Pack independent form, for anything that has to hold across batteries
            const float vbat = getBatteryVoltage() / 100.0f;
            if (vbat > 1.0f) {
                const float RPMKV = gov.currentHeadSpeed / (gov.throttleOutput * vbat);
                gov.motorRPMKV = ewma1FilterApply(&gov.motorRPMKVFilter, RPMKV);
            }
        }
    }
}

static float govCalcHeadspeedRate(float maxRate)
{
    return fmaxf(gov.fullHeadSpeed, gov.motorRPMK) * maxRate;
}

static void govDataUpdate(void)
{
    // Calculate effective throttle
    govGetInputThrottle();

    // Assume motor[0]
    const float motorRPM = getMotorRawRPMf(0);

    // Reject implausible samples before they can reach the PID.
    //
    // The PID error is derived from currentHeadSpeed, so an implausible RPM
    // reading is not merely a bad display value - it actively commands the
    // throttle. A burst of spurious pulses from the RPM sensor (the Hobbywing
    // style pickups around the motor phases see a lot of switching noise) doubles
    // the measured frequency, and a single such burst has been observed to cut
    // the throttle by 25% in flight.
    //
    // A genuine rotor cannot change speed by a large fraction of its current
    // speed between two samples, so comparing against the previous *filtered*
    // value is a pure comparator: it never trips on a real signal, which means it
    // adds no lag whatsoever. The window scales with the current speed rather
    // than the configured headspeed, so it stays meaningful while spooling up or
    // drooping. When it does trip we freeze the estimate instead of following the
    // bad sample, and leave the filter state untouched so recovery is immediate.
    //
    // Up and down are not the same failure.
    //
    // A rotor cannot accelerate by a large fraction of its own speed between two
    // samples: a 1.5x jump in one sample would need three orders of magnitude
    // more torque than the drivetrain can produce, so an upward jump is always a
    // sensor artifact and must never be followed, no matter how long it lasts.
    // Following it after the timeout is exactly what fed a false overspeed into
    // the PID and made the governor pull the throttle down.
    //
    // A downward step can be real - the throttle was cut, the rotor is slowing -
    // so that case still expires and lets the estimate follow, which keeps a
    // genuinely dead sensor from being masked forever.
    //
    // There is one upward case that is real, though: the very first spin-up.
    // The rpm sensor reads zero below its minimum frequency and then jumps
    // straight to the true speed, so from a standstill the first valid sample is
    // a large upward step. Freezing the estimate there leaves the governor blind
    // for as long as the rotor is spinning up, and because the spool-up throttle
    // is open loop the rotor then runs away (seen on 2026-11-07: estimate stuck
    // at 59 rpm while the head reached 2425 rpm against a 1150 target). So while
    // the estimate is still below the target the gate debounces like the
    // downward case and then follows; only at or above the target, and above the
    // absolute limit, is an upward step held indefinitely.
    const float prevFilteredRPM = gov.currentHeadSpeed / gov.mainGearRatio;
    const bool haveEstimate = gov.fullHeadSpeedRatio > GOV_HS_DETECT_RATIO;
    const float rpmWindow = fmaxf(GOV_HS_GLITCH_DELTA * prevFilteredRPM, gov.motorRPMGlitchMin);
    const bool rpmOverLimit = motorRPM > gov.motorRPMGlitchLimit;
    const bool rpmTooHigh = haveEstimate && (motorRPM > prevFilteredRPM + rpmWindow || rpmOverLimit);
    const bool rpmTooLow = haveEstimate && motorRPM < prevFilteredRPM - rpmWindow;
    const bool sampleGlitch = rpmTooHigh || rpmTooLow;
    const bool onTarget = gov.currentHeadSpeed >= gov.requestedHeadSpeed * GOV_HS_TRACKING_RATIO;
    const bool holdUp = rpmOverLimit || (rpmTooHigh && onTarget);

    gov.motorRPMGlitchHoldTime = sampleGlitch
        ? (gov.motorRPMGlitchHoldTime ? gov.motorRPMGlitchHoldTime : millis()) : 0;
    const bool holdExpired = gov.motorRPMGlitchHoldTime &&
        cmp32(millis(), gov.motorRPMGlitchHoldTime) > GOV_HS_FAULT_DELAY;

    // RPM signal is noisy - filtering is required
    float filteredRPM;
    if (sampleGlitch && (holdUp || !holdExpired))
        filteredRPM = prevFilteredRPM;              // freeze, do not touch the filter
    else
        filteredRPM = filterApply(&gov.motorRPMFilter, motorRPM);

    // Calculate headspeed from filtered motor speed
    gov.currentHeadSpeed = filteredRPM * gov.mainGearRatio;

    // Calculate current HS vs FullHS ratio
    gov.fullHeadSpeedRatio = gov.currentHeadSpeed / gov.fullHeadSpeed;

    // Detect stuck motor / startup problem
    const bool rpmError = ((gov.fullHeadSpeedRatio < GOV_HS_INVALID_RATIO || motorRPM < 10) && gov.throttleOutput > GOV_HS_INVALID_THROTTLE);

    // Detect RPM glitches
    const bool rpmGlitch = (fabsf(motorRPM - filteredRPM) > gov.motorRPMGlitchDelta || motorRPM > gov.motorRPMGlitchLimit);

    // Faults are debounced. A single bad sample is a sensor glitch, not a fault,
    // so it must never change the state or the throttle. Any clean sample in
    // between restarts the timer.
    //
    // Samples the plausibility gate above already rejected must not accumulate
    // fault time. Doing so defeated the gate completely: the freeze protected the
    // estimate for exactly as long as it took the noise timer to expire, and then
    // the state machine gave up on a signal that had never stopped being good.
    gov.motorRPMLossTime  = (rpmError  && !sampleGlitch) ?
        (gov.motorRPMLossTime  ? gov.motorRPMLossTime  : millis()) : 0;
    gov.motorRPMNoiseTime = (rpmGlitch && !sampleGlitch) ?
        (gov.motorRPMNoiseTime ? gov.motorRPMNoiseTime : millis()) : 0;

    gov.motorRPMLoss  = gov.motorRPMLossTime  && (cmp32(millis(), gov.motorRPMLossTime)  > GOV_HS_FAULT_DELAY);
    gov.motorRPMNoise = gov.motorRPMNoiseTime && (cmp32(millis(), gov.motorRPMNoiseTime) > GOV_HS_FAULT_DELAY);

    // Error cases
    const bool noErrors = !gov.motorRPMLoss && !gov.motorRPMNoise && !isForcedFallback();

    // Evaluate RPM signal quality
    // The debounced fault flags above are the only authority here. Checking the
    // raw sample would make a single zero reading look different from a single
    // spike, and a one-sample dropout would still drop the governor.
    if (noErrors && gov.fullHeadSpeedRatio > GOV_HS_DETECT_RATIO) {
        if (!gov.motorRPMDetectTime) {
            gov.motorRPMDetectTime = millis();
        }
    }
    else {
        if (gov.motorRPMDetectTime) {
            gov.motorRPMDetectTime = 0;
        }
    }

    // Headspeed is present if RPM is stable long enough
    gov.motorRPMGood = (gov.motorRPMDetectTime && cmp32(millis(),gov.motorRPMDetectTime) > GOV_HS_DETECT_DELAY);

    // Remember that the headspeed has been verified. After that a signal fault
    // may hold the throttle, but it must never cut the power.
    if (gov.motorRPMGood)
        gov.motorRPMLatch = true;
    else if (gov.fullHeadSpeedRatio < GOV_HS_DETECT_RATIO) {
        // The rotor has actually stopped (or never started).  A latch left over
        // from an earlier run would let the state machine treat a stationary
        // rotor as spinning, enter RECOVERY, and then apply a meaningful
        // throttle to a motor that is not turning.
        gov.motorRPMLatch = false;
    }

    // Calculate request ratio (HS or throttle)
    if (gov.govMode == GOV_MODE_DIRECT)
        gov.requestRatio = (gov.throttleInput > 0) ? gov.throttleOutput / gov.throttleInput : 0;
    else
        gov.requestRatio = (gov.motorRPMGood) ? gov.currentHeadSpeed / gov.requestedHeadSpeed : 0;

    // Voltage drop compensation
    gov.voltageCompGain = govCalcVoltCompGain();

    // Tail Torque Assist
    gov.ttaAdd = govCalcTTA();

    // Normalized RPM error
    const float newError = (gov.targetHeadSpeed - gov.currentHeadSpeed) / gov.fullHeadSpeed + gov.ttaAdd;
    const float newDiff = difFilterApply(&gov.differentiator, newError);

    // Update PID terms
    gov.P = gov.K * gov.Kp * newError;
    gov.C = gov.K * gov.Ki * newError * pidGetDT();
    gov.D = gov.K * gov.Kd * newDiff;

    // All precomps
    gov.F = govCalcFeedforward();
}

static void govThrottleSlewControl(float minThrottle, float maxThrottle, float upRate, float downRate)
{
    if (gov.throttleInputOff) {
        gov.targetHeadSpeed = 0;
        gov.throttleOutput = 0;
        gov.throttleSlew = 0;
    }
    else {
        // Limit input value range
        const float throttle = constrainf(gov.throttleInput, minThrottle, maxThrottle);

        // Limit change rate
        gov.throttleOutput = gov.throttleSlew = slewUpDownLimit(gov.throttleSlew, throttle, upRate, downRate);

        // Update headspeed target
        gov.targetHeadSpeed = gov.currentHeadSpeed;
    }
}


/** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **
 **
 ** Throttle limits only
 **
 ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **/

static void govUpdateLimitedThrottle(void)
{
    const float minThrottle = fmaxf(gov.idleThrottle, gov.minActiveThrottle);
    const float maxThrottle = gov.maxThrottle;

    gov.throttleOutput = isThrottleOff() ? 0 : constrainf(getThrottle(), minThrottle, maxThrottle);
}


/** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **
 **
 ** Direct throttle control (Simple External Gov or Throttle Curve)
 **
 ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **/

static void govDirectActiveControl(float minThrottle, float maxThrottle, float upRate, float downRate)
{
    float throttle = 0;

    // Limit input value range
    throttle = constrainf(gov.throttleInput, minThrottle, maxThrottle);

    // Limit change rate
    throttle = gov.throttleSlew = slewUpDownLimit(gov.throttleSlew, throttle, upRate, downRate);

    // TTA effect
    if (gov.useTorqueAssist) {
        throttle += throttle + throttle * gov.ttaAdd;
    }

    // Set output throttle
    gov.throttleOutput = fminf(throttle, gov.maxThrottle);
}

static void govUpdateDirectThrottle(void)
{
    switch (gov.state) {
        case GOV_STATE_THROTTLE_OFF:
            gov.throttleOutput = 0;
            gov.throttleSlew = 0;
            break;
        case GOV_STATE_THROTTLE_HOLD:
        case GOV_STATE_THROTTLE_IDLE:
            govThrottleSlewControl(gov.idleThrottle, gov.handoverThrottle, gov.throttleStartupRate, gov.throttleSpooldownRate);
            break;
        case GOV_STATE_SPOOLUP:
            govThrottleSlewControl(gov.minSpoolupThrottle, gov.maxSpoolupThrottle, gov.throttleSpoolupRate, gov.throttleSpooldownRate);
            break;
        case GOV_STATE_ACTIVE:
            govDirectActiveControl(gov.minActiveThrottle, gov.maxThrottle, gov.throttleTrackingRate, gov.throttleTrackingRate);
            break;
        case GOV_STATE_FALLBACK:
            govThrottleSlewControl(gov.minActiveThrottle, gov.maxThrottle, gov.throttleTrackingRate, gov.throttleTrackingRate);
            break;
        case GOV_STATE_AUTOROTATION:
            govThrottleSlewControl(gov.autoThrottle, gov.handoverThrottle, gov.throttleRecoveryRate, gov.throttleSpooldownRate);
            break;
        case GOV_STATE_RECOVERY:
        case GOV_STATE_BAILOUT:
            govThrottleSlewControl(gov.minSpoolupThrottle, gov.maxSpoolupThrottle, gov.throttleRecoveryRate, gov.throttleRecoveryRate);
            break;
        case GOV_STATE_BYPASS:
            govThrottleBypass(gov.throttleCurve, gov.idleThrottle, gov.maxThrottle, gov.throttleRecoveryRate);
            break;
        default:
            break;
    }
}

static void govUpdateDirectState(void)
{
    // Handle DISARM separately for SAFETY!
    if (!ARMING_FLAG(ARMED)) {
        govChangeState(GOV_STATE_THROTTLE_OFF);
    }
    // Governor bypassed / disabled
    else if (isGovBypass()) {
        govChangeState(GOV_STATE_BYPASS);
    }
    else {
        switch (gov.state)
        {
            // Throttle is OFF
            case GOV_STATE_THROTTLE_OFF:
                if (!gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                break;

            // Throttle is IDLE, follow with a limited ramupup rate.
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- if throttle > handover, move to SPOOLUP
            case GOV_STATE_THROTTLE_IDLE:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput > gov.handoverThrottle)
                    govChangeState(GOV_STATE_SPOOLUP);
                break;

            // Throttle is low. If it is a mistake, give a chance to recover.
            //  -- If throttle returns, move to RECOVERY
            //  -- When timer expires, move to OFF
            case GOV_STATE_THROTTLE_HOLD:
                if (gov.throttleInput > gov.handoverThrottle)
                    govChangeState(GOV_STATE_RECOVERY);
                else if (govStateTime() > gov.throttleHoldTimeout) {
                    if (gov.throttleInputOff)
                        govChangeState(GOV_STATE_THROTTLE_OFF);
                    else
                        govChangeState(GOV_STATE_THROTTLE_IDLE);
                }
                break;

            // Follow the throttle, with a limited ramp up rate.
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- If throttle < handover, move to IDLE
            //  -- Once throttle level reached, move to ACTIVE
            case GOV_STATE_SPOOLUP:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput < gov.handoverThrottle)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (gov.throttleOutput >= gov.throttleInput && gov.throttleInput >= gov.minActiveThrottle)
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Follow the throttle without ramp limits.
            //  -- If NO throttle, move to THROTTLE_HOLD
            //  -- If throttle < handover, move to AUTO or SPOOLING_UP
            case GOV_STATE_ACTIVE:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_HOLD);
                else if (gov.throttleInput < gov.handoverThrottle) {
                    if (isAutorotation())
                        govChangeState(GOV_STATE_AUTOROTATION);
                    else
                        govChangeState(GOV_STATE_THROTTLE_HOLD);
                }
                break;

            // Fallback not applicable here.
            case GOV_STATE_FALLBACK:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Follow the throttle, with a high(er) ramp rate.
            //  -- Once throttle is not ramping up any more, move to ACTIVE
            //  -- If throttle < handover, move to IDLE
            case GOV_STATE_RECOVERY:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput < gov.handoverThrottle)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (gov.throttleOutput >= gov.throttleInput && gov.throttleInput >= gov.minActiveThrottle)
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Follow throttle with high(er) ramp rate.
            //  -- If throttle is > handover, move to BAILOUT
            //  -- If timer expires, move to IDLE
            case GOV_STATE_AUTOROTATION:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput > gov.handoverThrottle)
                    govChangeState(GOV_STATE_BAILOUT);
                else if (!isAutorotation())
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (govStateTime() > gov.autorotationTimeout)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                break;

            // Follow the throttle, with a high(er) ramp rate.
            //  -- Once throttle is not ramping up any more, move to ACTIVE
            //  -- If throttle < handover, move back to AUTO
            case GOV_STATE_BAILOUT:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_HOLD);
                else if (gov.throttleInput < gov.handoverThrottle)
                    govChangeState(GOV_STATE_AUTOROTATION);
                else if (gov.throttleOutput >= gov.throttleInput && gov.throttleInput >= gov.minActiveThrottle)
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Bypass is now disabled, move to approriate state
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- If throttle > handover with RPM, move to RECOVERY
            //  -- Otherwise IDLE
            case GOV_STATE_BYPASS:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput > gov.handoverThrottle)
                    govChangeState(GOV_STATE_RECOVERY);
                else
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                break;

            // Should not be here
            default:
                govChangeState(GOV_STATE_THROTTLE_OFF);
                break;
        }
    }

    // Get throttle
    govUpdateDirectThrottle();
}


/** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **
 **
 ** Governed Speed Control
 **
 ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **/

/*
 * Spoolup shaping.
 *
 * The bottom of the throttle range is where the motor accelerates hardest and
 * where the tail rotor has the least authority, so it is crossed at a reduced
 * rate. This keeps the governor from stacking its own acceleration on top of
 * whatever the ESC does when the motor starts turning.
 *
 * The rate only depends on the current output, so there is no state and no
 * timer involved: the spoolup can never stall because of this.
 */
static float govSlowStartRate(float rate)
{
    return (gov.throttleSlew < GOV_SPOOLUP_SLOW_LIMIT) ? rate * GOV_SPOOLUP_SLOW_RATIO : rate;
}

// Throttle the spool-up should aim at.
//
// Normally the pilot's throttle curve, but capped by the steady-state throttle
// for the requested headspeed once the motor constant has been learned. This is
// what makes the open-loop spool-up self limiting: the cap comes from the motor
// model, not from the rpm estimate, so it holds even when the estimate is wrong.
// The very first spin-up after boot has no model yet and falls back to the input
// throttle; the model is learned as soon as the rotor is up to speed.
// Throttle that holds a headspeed on the pack that is connected right now.
//
// Uses the pack independent motor constant when it has been learned, so the
// answer follows the battery: the same headspeed needs roughly twice the
// throttle on a 7S pack that it does on 14S. Falls back to the older
// voltage dependent constant, and finally to "no bound" if nothing has been
// learned yet (the first spin-up after boot).
static float govSteadyThrottle(float headSpeed)
{
    const float vbat = getBatteryVoltage() / 100.0f;

    if (gov.motorRPMKV > 0.0f && vbat > 1.0f)
        return headSpeed / (gov.motorRPMKV * vbat);

    if (gov.motorRPMK > gov.fullHeadSpeed)
        return headSpeed / gov.motorRPMK;

    return headSpeed;
}

static float govSpoolupThrottleTarget(void)
{
    float target = gov.throttleInput;

    if (gov.useElectricMotor)
        target = fminf(target, govSteadyThrottle(gov.requestedHeadSpeed) * GOV_SPOOLUP_FF_MARGIN);

    return target;
}

static void govSpoolupControl(float minThrottle, float maxThrottle, float maxRate)
{
    if (gov.pidSpoolupActive)
    {
        // PID limits
        gov.P = constrainf(gov.P, gov.minP, gov.maxP);
        gov.I = constrainf(gov.I, gov.minI, gov.maxI);
        gov.D = constrainf(gov.D, gov.minD, gov.maxD);

        // Reset needed
        if (gov.stateResetReq) {
            // Update gov.I from current throttle
            gov.I = gov.throttleOutput - (gov.P + gov.D);

            // Do it once when requested
            gov.stateResetReq = false;
        }

        // Governor PID sum
        gov.pidSum = gov.P + gov.I + gov.C + gov.D;

        // Apply gov.C if pidsum not saturated
        if ((gov.pidSum > minThrottle || gov.C > 0) && (gov.pidSum < maxThrottle || gov.C < 0))
            gov.I += gov.C;

        // Limit value range
        gov.throttleOutput = gov.throttleSlew = constrainf(gov.pidSum, minThrottle, maxThrottle);

        // Update headspeed target
        gov.targetHeadSpeed = slewLimit(gov.targetHeadSpeed, gov.requestedHeadSpeed, govCalcHeadspeedRate(maxRate));
    }
    else
    {
        // Limit value range
        const float throttle = constrainf(govSpoolupThrottleTarget(), minThrottle, maxThrottle);

        // Update output throttle, slowly through the bottom of the range
        gov.throttleOutput = gov.throttleSlew = slewLimit(gov.throttleSlew, throttle, govSlowStartRate(maxRate));

        // Update headspeed target
        gov.targetHeadSpeed = gov.currentHeadSpeed;

        // Move to HS rampup, if applicable
        if (gov.usePidSpoolup && gov.throttleInput > gov.handoverThrottle && gov.throttleOutput > gov.handoverThrottle)
        {
            // Now HS control active
            gov.pidSpoolupActive = true;

            // Request reset
            gov.stateResetReq = true;
        }
    }

    // Update motor data
    govMotorConstantUpdate();
}

static void govPIDControl(float minThrottle, float maxThrottle, float maxRate)
{
    // PID limits
    gov.P = constrainf(gov.P, gov.minP, gov.maxP);
    gov.I = constrainf(gov.I, gov.minI, gov.maxI);
    gov.D = constrainf(gov.D, gov.minD, gov.maxD);
    gov.F = constrainf(gov.F, gov.minF, gov.maxF);

    // PID suspended
    if (isGovSuspend()) {
        gov.P = gov.C = gov.D = 0;
    }
    // Reset requested
    else if (gov.stateResetReq) {
        // Expected PID output
        const float pidTarget = gov.throttleOutput / gov.voltageCompGain;

        // P and D carry no meaning across a state change, and a stale P is
        // actively harmful: leaving fallback while the RPM reading was still
        // wrong handed the resync a P of -0.21, which was then cancelled by
        // pushing the integrator to full scale, and the throttle stepped 13
        // points in one sample. Clearing them first makes the resync produce
        // exactly the throttle that was already being commanded.
        gov.P = gov.D = 0;

        // Adjust I to prevent throttle jumps
        gov.I = pidTarget - (gov.P + gov.D + gov.F);

        // Do it once when requested
        gov.stateResetReq = false;
    }

    // Governor PIDF sum
    gov.pidSum = gov.P + gov.I + gov.C + gov.D + gov.F;

    // Generate throttle signal
    const float throttle = gov.pidSum * gov.voltageCompGain;

    // update minThrottle
    minThrottle = govCalcDynMinThrottle(minThrottle);

    // Apply gov.C if pidsum not saturated
    if ((throttle > minThrottle || gov.C > 0) && (throttle < maxThrottle || gov.C < 0))
        gov.I += gov.C;

    // Limit value range
    gov.throttleOutput = gov.throttleSlew = constrainf(throttle, minThrottle, maxThrottle);

    // Update headspeed target
    gov.targetHeadSpeed = slewLimit(gov.targetHeadSpeed, gov.requestedHeadSpeed, govCalcHeadspeedRate(maxRate));

    // Update motor data
    govMotorConstantUpdate();
}

/**
 * Recovery / bailout throttle control.
 *
 * The throttle is deliberately NOT ramped towards the input throttle any more.
 * In a governor setup the input curve is normally 100% (the governor is
 * expected to limit the headspeed), so ramping towards it drove a bailout from
 * throttle hold up towards full throttle regardless of the selected headspeed -
 * measured as a 5% overshoot at 2100 rpm, and much worse at lower headspeeds
 * where the same throttle is far above what the rotor needs.
 *
 * Instead the integrator is preloaded with the throttle the requested headspeed
 * needs.  The I term *is* the learned throttle in this controller, so that is
 * the natural home for the feedforward: the rotor then accelerates towards an
 * equilibrium that is exactly the requested headspeed.  That is simultaneously
 * the fastest acceleration the drivetrain can give (maximum torque surplus at
 * zero rpm) and impossible to overspeed.  The PID still trims the residual, so
 * a stale motor constant only costs tracking accuracy, never safety.
 */
static void govRecoveryControl(float minThrottle, float maxThrottle, float maxRate)
{
    if (gov.throttleInputOff) {
        gov.targetHeadSpeed = 0;
        gov.throttleOutput = 0;
        gov.throttleSlew = 0;
        return;
    }

    // Feedforward, applied once when the state is entered.
    if (gov.stateResetReq) {
        gov.P = gov.D = 0;

        if (gov.useElectricMotor && gov.motorRPMK > gov.fullHeadSpeed) {
            // The I term is in the pre-voltage-compensation domain (see the
            // pidTarget division in govPIDControl), so it must not be scaled
            // here: the output stage applies the compensation exactly once.
            gov.I = gov.requestedHeadSpeed / gov.motorRPMK;
        }
        else {
            // Motor constant not learned yet (first flight after boot).
            gov.I = gov.throttleInput;
        }

        gov.stateResetReq = false;
    }

    gov.P = constrainf(gov.P, gov.minP, gov.maxP);
    gov.I = constrainf(gov.I, gov.minI, gov.maxI);
    gov.D = constrainf(gov.D, gov.minD, gov.maxD);
    gov.F = constrainf(gov.F, gov.minF, gov.maxF);

    // Same bound as the spool-up: a recovery whose rpm estimate has gone stale
    // must not be able to integrate or P-drive its way to full throttle. The
    // margin is wider than the spool-up's because a recovery has to regain
    // speed quickly, and the output still has to be able to accelerate.
    if (gov.useElectricMotor)
        maxThrottle = fminf(maxThrottle, govSteadyThrottle(gov.requestedHeadSpeed) * GOV_RECOVERY_FF_MARGIN);

    gov.pidSum = gov.P + gov.I + gov.C + gov.D + gov.F;

    const float throttle = gov.pidSum * gov.voltageCompGain;

    minThrottle = govCalcDynMinThrottle(minThrottle);

    if ((throttle > minThrottle || gov.C > 0) && (throttle < maxThrottle || gov.C < 0))
        gov.I += gov.C;

    // Single ramp, so the preloaded integrator cannot step the output and a
    // stopped rotor still gets a gentle start.
    gov.throttleOutput = gov.throttleSlew = slewUpDownLimit(gov.throttleSlew,
            constrainf(throttle, minThrottle, maxThrottle), maxRate, maxRate);

    // Ramp the target headspeed; the PID error is the ramp tracking error.
    gov.targetHeadSpeed = slewLimit(gov.targetHeadSpeed, gov.requestedHeadSpeed,
                                    govCalcHeadspeedRate(maxRate));
}

static void govFallbackControl(float minThrottle, float maxThrottle, float maxRate)
{
    // Hold the throttle that was being commanded when the RPM estimate stopped
    // being trustworthy.
    //
    // This used to output I + F, i.e. it silently threw the P term away. On entry
    // that is a throttle step downwards in the exact moment the machine needs
    // power, and on the way out the integrator resync plus a stale P produced a
    // 13 percentage point jump in a single sample. Freezing the output makes both
    // transitions step free, which is what the slew below already promises.
    gov.pidSum = gov.throttleOutput;

    const float throttle = constrainf(gov.throttleOutput * gov.fallbackRatio, minThrottle, maxThrottle);

    // Never jump. The throttle is slewed, so that entering or leaving the
    // fallback state cannot change the headspeed abruptly.
    gov.throttleOutput = gov.throttleSlew = slewUpDownLimit(gov.throttleSlew, throttle, maxRate, gov.throttleSpooldownRate);
}

static void govRecoveryInit(void)
{
    // Start recovery from the current headspeed
    gov.targetHeadSpeed = gov.currentHeadSpeed;

    // Set initial output throttle value
    if (gov.useElectricMotor) {
        // Headspeed is still reasonably high. Motor constant has been acquired.
        //  => calculate estimated throttle for the target headspeed
        if (gov.motorRPMGood && gov.fullHeadSpeedRatio > 0.2f && gov.motorRPMK > gov.fullHeadSpeed) {
            const float estimate = fminf(gov.targetHeadSpeed / gov.motorRPMK, gov.requestRatio);

            // Never step the throttle. The estimate is only a starting point for
            // the rampup, so limit it to a small change from the current output.
            gov.throttleOutput = gov.throttleSlew = constrainf(estimate,
                    gov.throttleSlew - GOV_RECOVERY_MAX_STEP,
                    gov.throttleSlew + GOV_RECOVERY_MAX_STEP);
        }
    }
}

static void govThrottleBypass(const float *throttleCurve, float minThrottle, float maxThrottle, float maxRate)
{
    if (gov.throttleInputOff) {
        gov.targetHeadSpeed = 0;
        gov.throttleOutput = 0;
        gov.throttleSlew = 0;
        gov.bypassActive = false;
    }
    else {
        minThrottle = fmaxf(minThrottle, 1e-6f); // Prevent throttle from going down to 0

        const float throttle = govGetMappedThrottle(throttleCurve, minThrottle, maxThrottle);

        if (!gov.bypassActive) {
            // Limit change speed
            gov.throttleOutput = gov.throttleSlew = slewLimit(gov.throttleSlew, throttle, maxRate);

            // Bypass level reached
            if (gov.throttleOutput == throttle)
                gov.bypassActive = true;
        }
        else {
            gov.throttleOutput = gov.throttleSlew = throttle;
        }

        // Update headspeed target
        gov.targetHeadSpeed = gov.currentHeadSpeed;
    }
}

static void govUpdateGovernedThrottle(void)
{
    switch (gov.state) {
        case GOV_STATE_THROTTLE_OFF:
            gov.targetHeadSpeed = 0;
            gov.throttleOutput = 0;
            gov.throttleSlew = 0;
            break;
        case GOV_STATE_THROTTLE_HOLD:
        case GOV_STATE_THROTTLE_IDLE:
            // The motor starts turning in this state. The ESC decides how it
            // does that, but the throttle is brought up slowly underneath it.
            govThrottleSlewControl(gov.idleThrottle, gov.handoverThrottle,
                                   govSlowStartRate(gov.throttleStartupRate), gov.throttleSpooldownRate);
            break;
        case GOV_STATE_SPOOLUP:
            govSpoolupControl(gov.minSpoolupThrottle, gov.maxSpoolupThrottle, gov.throttleSpoolupRate);
            break;
        case GOV_STATE_ACTIVE:
            govPIDControl(gov.minActiveThrottle, gov.maxThrottle, gov.throttleTrackingRate);
            break;
        case GOV_STATE_FALLBACK:
            govFallbackControl(gov.minActiveThrottle, gov.maxThrottle, gov.throttleTrackingRate);
            break;
        case GOV_STATE_AUTOROTATION:
            govThrottleSlewControl(gov.autoThrottle, gov.handoverThrottle, gov.throttleRecoveryRate, gov.throttleSpooldownRate);
            break;
        case GOV_STATE_RECOVERY:
        case GOV_STATE_BAILOUT:
            govRecoveryControl(gov.minSpoolupThrottle, gov.maxSpoolupThrottle, gov.throttleRecoveryRate);
            break;
        case GOV_STATE_BYPASS:
            govThrottleBypass(gov.throttleCurve, gov.idleThrottle, gov.maxThrottle, gov.throttleRecoveryRate);
            break;
        default:
            break;
    }
}

static void govEnterRecoveryState(void)
{
    govChangeState(GOV_STATE_RECOVERY);
    govRecoveryInit();
}

static void govEnterBailoutState(void)
{
    govChangeState(GOV_STATE_BAILOUT);
    govRecoveryInit();
}

static void govUpdateGovernedState(void)
{
    // Handle DISARM separately for SAFETY!
    if (!ARMING_FLAG(ARMED)) {
        govChangeState(GOV_STATE_THROTTLE_OFF);
    }
    // Governor bypassed / disabled
    else if (isGovBypass()) {
        govChangeState(GOV_STATE_BYPASS);
    }
    else {
        switch (gov.state)
        {
            // Throttle is OFF
            case GOV_STATE_THROTTLE_OFF:
                if (!gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                break;

            // Throttle is IDLE, follow with a limited startup rate
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- if throttle > handover and stable RPM, move to SPOOLUP
            case GOV_STATE_THROTTLE_IDLE:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput > gov.handoverThrottle && gov.motorRPMGood)
                    govChangeState(GOV_STATE_SPOOLUP);
                break;

            // Throttle is moved from high to off. If it is a mistake, give a chance to recover
            //  -- When throttle returns high and motor runs, move to RECOVERY
            //  -- When timer expires, move to OFF/IDLE
            case GOV_STATE_THROTTLE_HOLD:
                if (gov.throttleInput > gov.handoverThrottle && (gov.motorRPMGood || gov.motorRPMLatch))
                    govEnterRecoveryState();
                else if (govStateTime() > gov.throttleHoldTimeout) {
                    if (gov.throttleInputOff)
                        govChangeState(GOV_STATE_THROTTLE_OFF);
                    else
                        govChangeState(GOV_STATE_THROTTLE_IDLE);
                }
                break;

            // Ramp up throttle until target is reached
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- Once 99% headspeed reached, move to ACTIVE
            //  -- If throttle reaches 95% before headspeed target, also move to ACTIVE
            //  -- If throttle < handover, move back to IDLE
            //  -- If no headspeed was ever detected, move to IDLE
            case GOV_STATE_SPOOLUP:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput < gov.handoverThrottle)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (!gov.motorRPMGood && !gov.motorRPMLatch)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (gov.currentHeadSpeed > gov.requestedHeadSpeed * 0.99f || gov.throttleOutput > gov.maxSpoolupThrottle * 0.95f)
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Governor active, maintain headspeed
            //  -- If NO throttle, move to THROTTLE_HOLD
            //  -- If no headspeed signal, move to FALLBACK
            //  -- If throttle < handover, move to AUTOROTATION or LOW
            case GOV_STATE_ACTIVE:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_HOLD);
                else if (gov.throttleInput < gov.handoverThrottle) {
                    if (isAutorotation())
                        govChangeState(GOV_STATE_AUTOROTATION);
                    else
                        govChangeState(GOV_STATE_THROTTLE_HOLD);
                }
                else if (!gov.motorRPMGood && govAllowFallback())
                    govChangeState(GOV_STATE_FALLBACK);
                break;

            // Fallback: No headspeed signal. Hold the throttle.
            //  -- If NO throttle, move to HOLD
            //  -- If throttle below handover, change state
            //  -- If headspeed recovers at target, move to ACTIVE
            //  -- If headspeed recovers below target, move to RECOVERY
            case GOV_STATE_FALLBACK:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_HOLD);
                else if (gov.throttleInput < gov.handoverThrottle) {
                    if (isAutorotation())
                        govChangeState(GOV_STATE_AUTOROTATION);
                    else
                        govChangeState(GOV_STATE_THROTTLE_HOLD);
                }
                else if (gov.motorRPMGood) {
                    if (gov.currentHeadSpeed > gov.requestedHeadSpeed * GOV_HS_RESUME_RATIO) {
                        // Headspeed is still on target. Resume the PID control
                        // directly; the state change re-syncs the integrator, so
                        // the throttle does not step.
                        govChangeState(GOV_STATE_ACTIVE);
                    }
                    else {
                        govEnterRecoveryState();
                    }
                }
                break;

            // Ramp up throttle until target headspeed is reached, with fast(er) ramp up.
            //  -- If NO throttle, move to THROTTLE_HOLD
            //  -- If no headspeed was ever detected, move to IDLE
            //  -- If throttle reaches 95%, move to ACTIVE
            //  -- Once 99% headspeed reached, move to ACTIVE
            case GOV_STATE_RECOVERY:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_HOLD);
                else if (gov.throttleInput < gov.handoverThrottle)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (!gov.motorRPMGood && !gov.motorRPMLatch)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (gov.currentHeadSpeed > gov.requestedHeadSpeed * 0.99f || gov.throttleOutput > gov.maxSpoolupThrottle * 0.95f)
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Throttle passthrough with ramp up limit
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- If throttle > handover with RPM, move to BAILOUT
            //  -- Map throttle to motor output
            case GOV_STATE_AUTOROTATION:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput > gov.handoverThrottle && (gov.motorRPMGood || gov.motorRPMLatch))
                    govEnterBailoutState();
                else if (!isAutorotation())
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                else if (govStateTime() > gov.autorotationTimeout)
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                break;

            // Ramp up throttle until target headspeed is reached, with fast(er) ramp up.
            //  -- If NO throttle, move to THROTTLE_HOLD
            //  -- If no headspeed detected, move back to AUTOROTATION
            //  -- If throttle < handover, move back to AUTOROTATION
            //  -- If throttle reaches 95%, move to ACTIVE
            //  -- Once 99% headspeed reached, move to ACTIVE
            case GOV_STATE_BAILOUT:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_HOLD);
                else if (gov.throttleInput < gov.handoverThrottle)
                    govChangeState(GOV_STATE_AUTOROTATION);
                else if (!gov.motorRPMGood && !gov.motorRPMLatch)
                    govChangeState(GOV_STATE_AUTOROTATION);
                else if (gov.currentHeadSpeed > gov.requestedHeadSpeed * 0.99f || gov.throttleOutput > gov.maxSpoolupThrottle * 0.95f)
                    govChangeState(GOV_STATE_ACTIVE);
                break;

            // Bypass is now disabled, move to approriate state
            //  -- If NO throttle, move to THROTTLE_OFF
            //  -- If throttle > handover with RPM, move to RECOVERY
            //  -- Otherwise IDLE
            case GOV_STATE_BYPASS:
                if (gov.throttleInputOff)
                    govChangeState(GOV_STATE_THROTTLE_OFF);
                else if (gov.throttleInput > gov.handoverThrottle && (gov.motorRPMGood || gov.motorRPMLatch))
                    govEnterRecoveryState();
                else
                    govChangeState(GOV_STATE_THROTTLE_IDLE);
                break;

            // Should not be here
            default:
                govChangeState(GOV_STATE_THROTTLE_OFF);
                break;
        }
    }

    // Update throttle and HS target
    govUpdateGovernedThrottle();
}


/** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **
 **
 ** Adjustment functions
 **
 ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **/

static void validateAndSetIdleAutoThrottle(uint8_t idleThrottle, uint8_t autoThrottle);
static void validateAndSetMinMaxThrottle(uint8_t minThrottle, uint8_t maxThrottle);

int get_ADJUSTMENT_GOV_GAIN(void)
{
    return currentPidProfile->governor.gain;
}

void set_ADJUSTMENT_GOV_GAIN(int value)
{
    currentPidProfile->governor.gain = value;
    gov.K = currentPidProfile->governor.gain / 100.0f;
}

int get_ADJUSTMENT_GOV_P_GAIN(void)
{
    return currentPidProfile->governor.p_gain;
}

void set_ADJUSTMENT_GOV_P_GAIN(int value)
{
    currentPidProfile->governor.p_gain = value;
    gov.Kp = currentPidProfile->governor.p_gain / 10.0f;
}

int get_ADJUSTMENT_GOV_I_GAIN(void)
{
    return currentPidProfile->governor.i_gain;
}

void set_ADJUSTMENT_GOV_I_GAIN(int value)
{
    currentPidProfile->governor.i_gain = value;
    gov.Ki = currentPidProfile->governor.i_gain / 10.0f;
}

int get_ADJUSTMENT_GOV_D_GAIN(void)
{
    return currentPidProfile->governor.d_gain;
}

void set_ADJUSTMENT_GOV_D_GAIN(int value)
{
    currentPidProfile->governor.d_gain = value;
    gov.Kd = currentPidProfile->governor.d_gain / 1000.0f;
}

int get_ADJUSTMENT_GOV_F_GAIN(void)
{
    return currentPidProfile->governor.f_gain;
}

void set_ADJUSTMENT_GOV_F_GAIN(int value)
{
    currentPidProfile->governor.f_gain = value;
    gov.Kf = currentPidProfile->governor.f_gain / 100.0f;
}

int get_ADJUSTMENT_GOV_TTA_GAIN(void)
{
    return currentPidProfile->governor.tta_gain;
}

void set_ADJUSTMENT_GOV_TTA_GAIN(int value)
{
    currentPidProfile->governor.tta_gain = value;
    govInitTTA((const pidProfile_t *)currentPidProfile);
}

int get_ADJUSTMENT_GOV_CYCLIC_FF(void)
{
    return currentPidProfile->governor.cyclic_weight;
}

void set_ADJUSTMENT_GOV_CYCLIC_FF(int value)
{
    currentPidProfile->governor.cyclic_weight = value;
    gov.cyclicWeight = currentPidProfile->governor.cyclic_weight / 100.0f;
}

int get_ADJUSTMENT_GOV_COLLECTIVE_FF(void)
{
    return currentPidProfile->governor.collective_weight;
}

void set_ADJUSTMENT_GOV_COLLECTIVE_FF(int value)
{
    currentPidProfile->governor.collective_weight = value;
    gov.collectiveWeight = currentPidProfile->governor.collective_weight / 100.0f;
}

int get_ADJUSTMENT_GOV_IDLE_THROTTLE(void)
{
    return governorConfig()->gov_idle_throttle;
}

void set_ADJUSTMENT_GOV_IDLE_THROTTLE(int value)
{
    validateAndSetIdleAutoThrottle(value, governorConfig()->gov_auto_throttle);
    gov.autoThrottle = governorConfig()->gov_auto_throttle / 1000.0f;
    gov.idleThrottle = governorConfig()->gov_idle_throttle / 1000.0f;
    gov.minSpoolupThrottle = gov.idleThrottle;
}

int get_ADJUSTMENT_GOV_AUTO_THROTTLE(void)
{
    return governorConfig()->gov_auto_throttle;
}

void set_ADJUSTMENT_GOV_AUTO_THROTTLE(int value)
{
    validateAndSetIdleAutoThrottle(governorConfig()->gov_idle_throttle, value);
    gov.autoThrottle = governorConfig()->gov_auto_throttle / 1000.0f;
    gov.idleThrottle = governorConfig()->gov_idle_throttle / 1000.0f;
    gov.minSpoolupThrottle = gov.idleThrottle;
}

int get_ADJUSTMENT_GOV_MAX_THROTTLE(void)
{
    return currentPidProfile->governor.max_throttle;
}

void set_ADJUSTMENT_GOV_MAX_THROTTLE(int value)
{
    validateAndSetMinMaxThrottle(currentPidProfile->governor.min_throttle, value);
    gov.maxThrottle = currentPidProfile->governor.max_throttle / 100.0f;
    gov.minActiveThrottle = currentPidProfile->governor.min_throttle / 100.0f;
    gov.maxSpoolupThrottle = gov.maxThrottle;
}

int get_ADJUSTMENT_GOV_MIN_THROTTLE(void)
{
    return currentPidProfile->governor.min_throttle;
}

void set_ADJUSTMENT_GOV_MIN_THROTTLE(int value)
{
    validateAndSetMinMaxThrottle(value, currentPidProfile->governor.max_throttle);
    gov.minActiveThrottle = currentPidProfile->governor.min_throttle / 100.0f;
}

int get_ADJUSTMENT_GOV_HEADSPEED(void)
{
    return currentPidProfile->governor.headspeed;
}

void set_ADJUSTMENT_GOV_HEADSPEED(int value)
{
    currentPidProfile->governor.headspeed = value;
    gov.fullHeadSpeed = constrainf(value, 100, 50000);
    gov.requestedHeadSpeed = gov.fullHeadSpeed;
}

int get_ADJUSTMENT_GOV_YAW_FF(void)
{
    return currentPidProfile->governor.yaw_weight;
}

void set_ADJUSTMENT_GOV_YAW_FF(int value)
{
    currentPidProfile->governor.yaw_weight = value;
    gov.yawWeight = value / 100.0f;
}


/** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **
 **
 ** Loop update function
 **
 ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **/

// Independent overspeed protection.
//
// The governor can only reduce power, never brake, so a brief overshoot while
// the rotor unloads is physics and must not be fought. A *sustained* overspeed
// is a different thing: it means the control loop is wrong - usually because the
// rpm estimate went stale - and the governor cannot see it, because the estimate
// is exactly what is broken. So this check deliberately does not use
// gov.currentHeadSpeed; it uses the motor-filtered headspeed instead, which is a
// different filter fed by the same sensor, and it only trips once the headspeed
// has stayed above the limit for a full second.
//
// 2026-11-04: 1900 target, 2435 peak (+28%) for well under a second while the
// rotor unloaded in a maneuver - must NOT trip.
// 2026-11-07: 1150 target, 2425 rpm held for ten seconds while the estimate sat
// at 59 rpm - must trip.
//
// Two tiers, both expressed as ratios of the target so they mean the same thing
// on a 450 as on a 700. The soft tier waits long enough to ignore a maneuver's
// unload transient; the hard tier does not rely on the machine being slow - a
// light rotor with a strong motor can pass any given speed very quickly, so far
// enough over it gets cut promptly whatever the aircraft's dynamics are.
//
// The tiers keep separate timers. They used to share one, with the delay chosen
// per frame, which meant a single sample above 1.5x shortened the threshold that
// a 1.2x run had already been accumulating against. On 2026-11-22 that cut the
// throttle during a rescue at 199.59 s after 310 ms, although neither tier had
// been continuously violated for its own delay - the 1.5x excursions that flight
// lasted 147 ms at most, and the whole 1.2x run 307 ms.
#define GOV_OVERSPEED_TRIP_RATIO        1.20f
#define GOV_OVERSPEED_TRIP_DELAY        1000
#define GOV_OVERSPEED_HARD_RATIO        1.50f
#define GOV_OVERSPEED_HARD_DELAY        250

// Rotor acceleration ceiling, used only to tell the rotor from the pickup.
//
// Measured worst case in flight is ~600 rpm/s (2026-11-23); even a rotor
// free-wheeling down after a power cut stays under 2000. The RPM pickup, on the
// other hand, produces steps of 13000-51000 rpm/s under load (14 events across
// the 12 flights of 2026-11-22). 8000 sits an order of magnitude above anything
// physical and well below the artifact.
//
// The rate is measured against a slow reference rather than sample to sample,
// because a single-sample difference at 3.2 kHz is dominated by filter noise and
// would need a threshold so wide it stopped discriminating. 50 ms averages that
// noise out and is still short enough that a genuine run-away cannot hide.
#define GOV_OVERSPEED_MAX_ACCEL         8000.0f
#define GOV_OVERSPEED_SLOW_TAU          0.050f

// Two gates decide whether an overspeed is worth acting on at all.
//
// The ratio alone was not enough. On 2026-12-12 the ESC folded back and held the
// rotor at 1630 rpm while the request was 1250: the reading was over the limit
// for 3.5 s, the check cut the throttle, and nothing changed, because the
// governor was not feeding that overspeed in the first place. The same shape
// appears in any fast negative-pitch descent, where the airflow drives the rotor
// while the governor sits at idle.
//
//  1. A reading still falling towards the target is a transition, not a fault.
//     Measured: a healthy 2150->1250 downshift takes 1.7-2.0 s to reach 1.2x and
//     falls at 400-600 rpm/s, two orders of magnitude past this gate, while a
//     real run-away rises at 100-400 rpm/s.
//  2. A reading the governor is not feeding cannot be a run-away: cutting does
//     not slow such a rotor, it only costs the recovery. This gate guards the
//     cut only - clamping lowers the output, which would satisfy it immediately.
//
// The soft tier no longer cuts. It clamps the output to the steady throttle for
// the request, which is what actually removes an over-fed rotor's authority, and
// it stays armed so the clamp is re-applied every loop until the reading is back
// inside the limit (a one-shot clamp lets the integrator climb for a whole
// second and produces a 1 Hz limit cycle - caught in the closed-loop sim).
#define GOV_OVERSPEED_CONVERGE_RATE     0.002f
#define GOV_OVERSPEED_FEEDING_MARGIN    1.2f

static uint32_t govOverspeedSoftTime;
static uint32_t govOverspeedHardTime;
static bool     govOverspeedHeld;   // power already cut; wait for the rotor
static float    govOverspeedSlow;

static void govOverspeedCut(void)
{
    gov.P = gov.D = gov.C = gov.F = 0;
    gov.I = 0;
    gov.pidSum = 0;
    gov.throttleOutput = gov.throttleSlew = 0;
    govOverspeedHeld = true;
}

static void govOverspeedCheck(void)
{
    if (!ARMING_FLAG(ARMED) || gov.requestedHeadSpeed <= 0) {
        govOverspeedSoftTime = 0;
        govOverspeedHardTime = 0;
        govOverspeedHeld = false;
        govOverspeedSlow = 0;
        return;
    }

    const float headSpeed = getHeadSpeedf();
    const float requested = gov.requestedHeadSpeed;

    if (headSpeed <= requested * GOV_OVERSPEED_TRIP_RATIO) {
        govOverspeedSoftTime = 0;
        govOverspeedHardTime = 0;
        govOverspeedHeld = false;
        govOverspeedSlow = 0;
        return;
    }

    if (govOverspeedSlow <= 0.0f)
        govOverspeedSlow = headSpeed;
    govOverspeedSlow += (headSpeed - govOverspeedSlow) * (pidGetDT() / GOV_OVERSPEED_SLOW_TAU);
    const float rate = (headSpeed - govOverspeedSlow) / GOV_OVERSPEED_SLOW_TAU;

    // Gate 1: the reading is still coming down towards the target.
    if (rate < -GOV_OVERSPEED_CONVERGE_RATE * gov.fullHeadSpeed) {
        govOverspeedSoftTime = 0;
        govOverspeedHardTime = 0;
        govOverspeedHeld = false;
        return;
    }

    // Latched cut: keep the power off until the reading is back inside the limit,
    // otherwise the loop rebuilds the throttle and cuts again every 250 ms.
    if (govOverspeedHeld) {
        govOverspeedCut();
        return;
    }

    const uint32_t now = millis() ? millis() : 1;
    const float steady = govSteadyThrottle(requested);

    // govSteadyThrottle() answers with a throttle fraction once the motor model
    // has been learned, and with the headspeed itself (a number far above 1)
    // when it has not. On the very first spin-up after boot there is no model,
    // so the gates below must not silently disable the protection.
    const bool haveModel = (steady <= 1.0f);

    if (headSpeed > requested * GOV_OVERSPEED_HARD_RATIO) {
        // A reading climbing faster than the rotor physically can is the pickup.
        if (rate > GOV_OVERSPEED_MAX_ACCEL) {
            govOverspeedHardTime = 0;
            return;
        }

        // Gate 2: never cut a rotor the governor is not feeding.
        if (haveModel && gov.throttleOutput <= steady * GOV_OVERSPEED_FEEDING_MARGIN) {
            govOverspeedHardTime = 0;
            govOverspeedSoftTime = 0;
            return;
        }

        if (!govOverspeedHardTime) {
            govOverspeedHardTime = now;
            return;
        }

        if (cmp32(now, govOverspeedHardTime) <= GOV_OVERSPEED_HARD_DELAY)
            return;

        govOverspeedCut();
        return;
    }

    govOverspeedHardTime = 0;

    if (!govOverspeedSoftTime) {
        govOverspeedSoftTime = now;
        return;
    }

    if (cmp32(now, govOverspeedSoftTime) <= GOV_OVERSPEED_TRIP_DELAY)
        return;

    if (haveModel) {
        const float pidCeiling = steady / gov.voltageCompGain;

        if (gov.I + gov.P + gov.D + gov.F > pidCeiling)
            gov.I = pidCeiling - (gov.P + gov.D + gov.F);

        if (gov.throttleOutput > steady)
            gov.throttleOutput = gov.throttleSlew = steady;
    }
    else {
        // No motor model yet (the first spin-up after boot): cut instead.
        govOverspeedCut();
    }
}

void governorUpdate(void)
{
    switch (gov.govMode)
    {
        case GOV_MODE_LIMIT:
            govUpdateLimitedThrottle();
            break;

        case GOV_MODE_DIRECT:
            govDataUpdate();
            govUpdateDirectState();
            break;

        case GOV_MODE_ELECTRIC:
        case GOV_MODE_NITRO:
            govDataUpdate();
            govUpdateGovernedState();
            govOverspeedCheck();
            govDebugUpdate();

            break;

        default:
            gov.throttleOutput = getThrottle();
            break;
    }
}


/** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **
 **
 ** Init functions
 **
 ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** ** **/

static void validateAndSetIdleAutoThrottle(uint8_t idleThrottle, uint8_t autoThrottle)
{
    const int maxIdle = constrain(governorConfig()->gov_handover_throttle * 10 - 1, 0, 250);

    idleThrottle = constrain(idleThrottle, 0, maxIdle);
    autoThrottle = constrain(autoThrottle, idleThrottle, maxIdle);

    governorConfigMutable()->gov_idle_throttle = idleThrottle;
    governorConfigMutable()->gov_auto_throttle = autoThrottle;
}

static void validateAndSetMinMaxThrottle(uint8_t minThrottle, uint8_t maxThrottle)
{
    maxThrottle = constrain(maxThrottle, governorConfig()->gov_handover_throttle, 100);
    minThrottle = constrain(minThrottle, 10, maxThrottle);

    currentPidProfile->governor.min_throttle = minThrottle;
    currentPidProfile->governor.max_throttle = maxThrottle;
}

void INIT_CODE validateAndFixGovernorConfig(void)
{
    if (governorConfig()->gov_mode < GOV_MODE_ELECTRIC) {
        if (governorConfig()->gov_throttle_type == GOV_THROTTLE_SWITCH) {
            governorConfigMutable()->gov_throttle_type = GOV_THROTTLE_NORMAL;
        }
    }

    governorConfigMutable()->gov_handover_throttle =
        constrain(governorConfig()->gov_handover_throttle, 10, 100);

    validateAndSetIdleAutoThrottle(
        governorConfig()->gov_idle_throttle,
        governorConfig()->gov_auto_throttle
    );
}

void INIT_CODE validateAndFixGovernorProfile(void)
{
    pidProfile_t * pidProfile = currentPidProfile;

    if (governorConfig()->gov_mode < GOV_MODE_ELECTRIC) {
        CLEAR_BIT(pidProfile->governor.flags,
            BIT(GOV_FLAG_FALLBACK_PRECOMP) |
            BIT(GOV_FLAG_VOLTAGE_COMP) |
            BIT(GOV_FLAG_PID_SPOOLUP) |
            BIT(GOV_FLAG_DYN_MIN_THROTTLE));
    }

    validateAndSetMinMaxThrottle(
        pidProfile->governor.min_throttle,
        pidProfile->governor.max_throttle
    );
}

static void INIT_CODE govInitTTA(const pidProfile_t *pidProfile)
{
    if ((gov.govMode == GOV_MODE_DIRECT || gov.govMode == GOV_MODE_ELECTRIC) &&
        pidProfile->governor.tta_gain > 0 && pidProfile->governor.tta_limit > 0)
    {
        gov.ttaGain = mixerRotationSign() * pidProfile->governor.tta_gain / -125.0f;
        gov.ttaLimit = pidProfile->governor.tta_limit / 100.0f;
        gov.useTorqueAssist = true;

        if (gov.govMode == GOV_MODE_ELECTRIC)
            gov.ttaGain /= gov.K * gov.Kp;
    }
    else
    {
        gov.ttaGain = 0;
        gov.ttaLimit = 0;
        gov.useTorqueAssist = false;
    }
}

void INIT_CODE governorInitProfile(const pidProfile_t *pidProfile)
{
    if (gov.govMode)
    {
        validateAndFixGovernorProfile();

        gov.stateResetReq = true;

        gov.useHsAdjustment = (gov.throttleType == GOV_THROTTLE_SWITCH);
        gov.useFallbackPrecomp = (pidProfile->governor.flags & BIT(GOV_FLAG_FALLBACK_PRECOMP));
        gov.usePidSpoolup = (pidProfile->governor.flags & BIT(GOV_FLAG_PID_SPOOLUP));
        gov.useElectricMotor = (gov.govMode == GOV_MODE_ELECTRIC);
        gov.useDynMinThrottle = (pidProfile->governor.flags & BIT(GOV_FLAG_DYN_MIN_THROTTLE)) && gov.useElectricMotor;
        gov.useVoltageComp = (pidProfile->governor.flags & BIT(GOV_FLAG_VOLTAGE_COMP)) && (getBatteryVoltageSource() == VOLTAGE_METER_ADC) && gov.useElectricMotor;
        gov.useAutorotation = (gov.autorotationTimeout > 0);

        gov.K  = pidProfile->governor.gain / 100.0f;
        gov.Kp = pidProfile->governor.p_gain / 10.0f;
        gov.Ki = pidProfile->governor.i_gain / 10.0f;
        gov.Kd = pidProfile->governor.d_gain / 1000.0f;
        gov.Kf = pidProfile->governor.f_gain / 100.0f;

        gov.maxP = pidProfile->governor.p_limit / 100.0f;
        gov.maxI = pidProfile->governor.i_limit / 100.0f;
        gov.maxD = pidProfile->governor.d_limit / 100.0f;
        gov.maxF = pidProfile->governor.f_limit / 100.0f;

        gov.minP = -gov.maxP;
        gov.minI = -gov.maxI;
        gov.minD = -gov.maxD;
        gov.minF = 0;

        gov.maxThrottle = pidProfile->governor.max_throttle / 100.0f;
        gov.minActiveThrottle = pidProfile->governor.min_throttle / 100.0f;

        gov.minSpoolupThrottle = gov.idleThrottle;
        gov.maxSpoolupThrottle = gov.maxThrottle;

        gov.voltageCompGain = 1.0f;

        gov.fallbackRatio = (100 - constrain(pidProfile->governor.fallback_drop, 0, 50)) / 100.0f;

        gov.dynMinThrottle = pidProfile->governor.dyn_min_throttle / 100.0f;

        gov.yawWeight = pidProfile->governor.yaw_weight / 100.0f;
        gov.cyclicWeight = pidProfile->governor.cyclic_weight / 100.0f;
        gov.collectiveWeight = pidProfile->governor.collective_weight / 100.0f;
        gov.collectiveCurve = pidProfile->governor.collective_curve;

        gov.fullHeadSpeed = constrainf(pidProfile->governor.headspeed, 100, 50000);
        gov.fullHeadSpeedRatio = 1.0f;
        gov.requestedHeadSpeed = gov.fullHeadSpeed;

        gov.motorRPMGlitchDelta = (gov.fullHeadSpeed / gov.mainGearRatio) * GOV_HS_GLITCH_DELTA;
        gov.motorRPMGlitchLimit = (gov.fullHeadSpeed / gov.mainGearRatio) * GOV_HS_GLITCH_LIMIT;
        gov.motorRPMGlitchMin   = (gov.fullHeadSpeed / gov.mainGearRatio) * GOV_HS_GLITCH_MIN;

        govInitTTA(pidProfile);
    }
}

static float INIT_CODE govCalcRate(uint16_t param, uint16_t min, uint16_t max)
{
    if (param)
        return 10 * pidGetDT() / constrain(param,min,max);
    else
        return 0;
}

void INIT_CODE governorInit(const pidProfile_t *pidProfile)
{
    if (getMotorCount() > 0)
    {
        validateAndFixGovernorConfig();

        gov.state = GOV_STATE_THROTTLE_OFF;

        gov.govMode = governorConfig()->gov_mode;
        gov.throttleType = governorConfig()->gov_throttle_type;

        switch (gov.govMode)
        {
            case GOV_MODE_LIMIT:
            case GOV_MODE_DIRECT:
                break;
            case GOV_MODE_ELECTRIC:
            case GOV_MODE_NITRO:
                if (!isMotorFastRpmSourceActive(0)) {
                    setArmingDisabled(ARMING_DISABLED_GOVERNOR);
                    setArmingDisabled(ARMING_DISABLED_RPM_SIGNAL);
                    gov.govMode = GOV_MODE_NONE;
                }
                break;
            default:
                gov.govMode = GOV_MODE_NONE;
                break;
        }

        if (gov.govMode)
        {
            gov.mainGearRatio = getMainGearRatio();

            gov.throttleStartupRate  = govCalcRate(governorConfig()->gov_startup_time, 1, 600);
            gov.throttleSpoolupRate  = govCalcRate(governorConfig()->gov_spoolup_time, 1, 600);
            gov.throttleTrackingRate = govCalcRate(governorConfig()->gov_tracking_time, 1, 600);
            gov.throttleRecoveryRate = govCalcRate(governorConfig()->gov_recovery_time, 1, 600);
            gov.throttleSpooldownRate  = govCalcRate(governorConfig()->gov_spooldown_time, 1, 600);

            gov.throttleHoldTimeout  = governorConfig()->gov_throttle_hold_timeout * 100;
            gov.autorotationTimeout = governorConfig()->gov_autorotation_timeout * 1000;

            gov.idleThrottle = governorConfig()->gov_idle_throttle / 1000.0f;
            gov.autoThrottle = governorConfig()->gov_auto_throttle / 1000.0f;

            gov.handoverThrottle = governorConfig()->gov_handover_throttle / 100.0f;

            for (int i=0; i<GOV_THROTTLE_CURVE_POINTS; i++)
                gov.throttleCurve[i] = governorConfig()->gov_bypass_throttle[i] / 200.0f;

            difFilterInit(&gov.differentiator, governorConfig()->gov_d_filter / 10.0f, gyro.targetRateHz);

            ewma1FilterInit(&gov.motorRPMKFilter, GOV_RPM_K_CUTOFF, gyro.targetRateHz);
            ewma1FilterInit(&gov.motorRPMKVFilter, GOV_RPM_K_CUTOFF, gyro.targetRateHz);

            lowpassFilterInit(&gov.motorVoltageFilter, LPF_PT2, governorConfig()->gov_pwr_filter, gyro.targetRateHz, 0);
            lowpassFilterInit(&gov.motorRPMFilter, LPF_PT2, governorConfig()->gov_rpm_filter, gyro.targetRateHz, 0);
            gov.motorRPMGlitchHoldTime = 0;
            lowpassFilterInit(&gov.ttaFilter, LPF_PT2, governorConfig()->gov_tta_filter, gyro.targetRateHz, 0);
            lowpassFilterInit(&gov.precompFilter, LPF_PT2, governorConfig()->gov_ff_filter, gyro.targetRateHz, 0);

            governorInitProfile(pidProfile);
        }
    }
}
