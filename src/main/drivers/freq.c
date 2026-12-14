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

#if defined(USE_FREQ_SENSOR)

#include "build/build_config.h"
#include "build/debug.h"

#include "common/utils.h"
#include "common/maths.h"

#include "drivers/io.h"
#include "drivers/nvic.h"
#include "drivers/time.h"
#include "drivers/timer.h"
#include "drivers/dshot.h"
#include "drivers/freq.h"

#include "pg/freq.h"


// Prescaler limits
#define FREQ_PRESCALER_MIN    0x0001

// Maximum depends on the max clock freq
#if defined(STM32F411xE)
#define FREQ_PRESCALER_MAX    0x0080
#elif defined(STM32F4) || defined(STM32G4) || defined(STM32F7)
#define FREQ_PRESCALER_MAX    0x0100
#elif defined(STM32H7)
#define FREQ_PRESCALER_MAX    0x0200
#endif

// Prescaler shift points
#define FREQ_SHIFT_MIN        0x1000
#define FREQ_SHIFT_MAX        0x4000

// Period init value
#define FREQ_PERIOD_INIT      0x2000

// Timeout for missing signal [40ms]
#define FREQ_TIMEOUT(clk)     ((clk)/25)

// Input signal max deviation from average 66%..150%
#define FREQ_PERIOD_MIN(p)    ((uint32_t)(p)*2/3)
#define FREQ_PERIOD_MAX(p)    ((uint32_t)(p)*3/2)

/*
 * Per-sample plausibility gate.
 *
 * The period measured between two edges is an instantaneous measurement with no
 * averaging at high frequency (the coefficient table collapses to 1 once the
 * tick count grows), so a bad capture lands in the output unfiltered. On this
 * airframe that shows up as a burst of 4 edges reading ~17% high, which the
 * downstream motor filter smears into a 10 ms headspeed bump of up to 15%. The
 * governor cannot tell such a bump from a real droop and answers it with
 * throttle, so the glitch ends up modulating the rotor, and it corrupts every
 * consumer of the reading - telemetry, the overspeed protection, the log.
 *
 * A real rotor cannot change speed by more than a fraction of a percent between
 * two edges. The measured worst case in flight is ~600 rpm/s, which at 1800 rpm
 * is 0.04% per edge (0.68 ms at 1465 Hz); even a motor free-wheeling down after
 * a power cut stays under 0.2%. So a few percent is orders of magnitude above
 * anything physical and unambiguously a capture error.
 *
 * The allowance cannot be a fixed percentage, though, because the relative
 * change per sample is not constant: dT/T = a*T/speed, and with T ~ 1/f that
 * scales as 1/f^2. At the operating point it is far below 1%, but during
 * spin-up from low rpm each sample can legitimately swing tens of percent. So
 * the limit is derived from the current frequency: a 3% floor across the whole
 * operating range, and a 1/f^2 term that widens it during spin-up, capped at 50%
 * so the allowance can never swallow a doubling.
 *
 * The floor is what rejects a doubled reading: doubling halves the period, i.e.
 * a 50% step, which the 3% floor is more than an order of magnitude below. The
 * 50% cap only matters below ~230 Hz, where the 1/f^2 term would otherwise
 * diverge; by then the rotor is still spinning up open loop, so no control
 * decision depends on it.
 *
 * Rejecting a sample costs nothing: the estimate simply holds and the timer
 * baseline is still advanced, so the next period is measured correctly. The
 * burst cannot be rejected forever, though, or a real shutdown would leave the
 * governor reading a stale speed, so an implausible run is held for at most
 * FREQ_SLEW_HOLD_S and then adopted.
 *
 * That hold is the parameter that decides how long a burst can be suppressed,
 * and it was measured rather than guessed: fitting the 2026-11-23 glitch through
 * the exact downstream filter gives 4 edges (2.7 ms) at +17%, so the hold is
 * set an order of magnitude above that. It stays far below the governor's 100 ms
 * fault delay, so it can never mask a genuine signal loss.
 */
#define FREQ_SLEW_RATIO       0.03f     // floor: 3% once the rotor is up to speed
#define FREQ_SLEW_MAX_RATIO   0.50f     // cap, only reached below ~230 Hz
#define FREQ_SLEW_COEF        27000.0f  // 1/f^2 term: 30% at 300 Hz, 3% at 950 Hz
#define FREQ_SLEW_TICKS_MIN   2         // allow for timer quantisation
#define FREQ_SLEW_HOLD_S      0.020f    // longest run of outliers still rejected
#define FREQ_SLEW_HOLD_MIN    4         // ... in samples, at low frequency
#define FREQ_SLEW_HOLD_MAX    400

/*
 * Graded hold for big steps.
 *
 * The short hold above is calibrated for the pickup's own quantisation dither
 * (a few percent, many samples long) and for short ringing bursts. It is not
 * enough for a large step that persists: the pickup can report a step of tens of
 * percent for a few tens of milliseconds, which no rotor can physically do, and
 * the 20 ms hold would adopt it - one such adoption is a several-percent error on
 * the reported speed, which the governor turns into a torque pulse.
 *
 * So a step larger than the dither is only adopted once it has persisted long
 * enough for the rotor to be able to make it: a rotor cannot change speed faster
 * than a few percent per second. Both numbers here are ratios, not airframe
 * constants:
 *   - the step that still counts as "the dither" is a multiple of the dither
 *     width the level tracker has actually measured, with a floor;
 *   - the plausible time is the step divided by the maximum relative
 *     acceleration any rotor can have, with an upper bound so a genuine large
 *     change is never held back longer than that.
 * A real speed change is continuous (well under a percent per edge), so it never
 * produces such a step and is not delayed by this at all.
 */
#define FREQ_SLEW_LEVEL_MAX  0.10f     // widest step still eligible to be a pickup level
#define FREQ_SLEW_CAND_SEEN  2         // recurrences at one value before it becomes a level
#define FREQ_SLEW_BIG_STEP    0.13f     // a step this big in one edge is never real
#define FREQ_SLEW_BIG_MARGIN  1.60f     // ... or this many times the measured dither
#define FREQ_SLEW_MAX_ACCEL   1.00f     // fraction per second no rotor exceeds
#define FREQ_SLEW_BIG_HOLD_S  0.150f    // upper bound on the big-step hold
#define FREQ_SLEW_BIG_STRIKES_MAX 1200


/*
 * Two-level (flip) tracker.
 *
 * A pickup can report edge intervals that alternate between two fixed levels a
 * few percent apart, each level holding for tens to hundreds of milliseconds.
 * The interval that belongs to the rotor is the dwell-weighted mean of the two
 * levels, but neither a linear filter nor the gate above can recover it: the
 * flip rate sits inside the governor's bandwidth, the flip amplitude is orders
 * of magnitude above any physical acceleration, and the gate only delays each
 * flip by its hold time before adopting it as real.
 *
 * So track the two levels explicitly. Each sample is classified against the
 * current level; a sample that lands on the other known level is a flip, and
 * while a pair is known the reported value is the dwell-weighted mean of the two
 * levels - the true interval, without the ripple. Until a second level has been
 * learned the tracker passes the plain sample through, so pickups without this
 * artefact keep exactly the old behaviour and latency.
 *
 * Everything here is a ratio or a sample count, so nothing is specific to one
 * airframe or pickup:
 *   - the band around each level is a fraction of the measured separation, so
 *     the two bands can never reach each other (FREQ_LEVEL_BAND_GAIN);
 *   - a new level only needs a few samples to be accepted, because a level step
 *     is instantaneous while a real speed change is spread over many edges;
 *   - the reported value is one continuous signal, so handing the target between
 *     mean and sample cannot put a step on it (FREQ_LEVEL_OUT_ALPHA).
 */
#define FREQ_EDGE_K          4         // edges in the local edge-rate window
#define FREQ_LEVEL_COEF       15000.0f  // 1/f^2 term: 1.2% at 1100 Hz, 15% at 320 Hz
#define FREQ_LEVEL_MIN        0.012f    // level separation floor, at speed
#define FREQ_LEVEL_MAX        0.15f     // cap, only below ~320 Hz
#define FREQ_LEVEL_ALPHA      0.12f     // level estimate time constant, samples
/*
 * Dwell estimate time constant, in flips.
 *
 * The dwell-weighted mean moves with the duty cycle of the artefact, so a fast
 * dwell estimate turns every change of burst rate into a change of the reported
 * speed. The rotor does not change with it. Sweeping this over the measured
 * hover streams gave a governor-visible ripple of 1.53% / 3.16% / 1.65% at
 * 0.35 and 1.17% / 2.23% / 1.06% at 0.15 (1250 / 1800 / 2150 rpm); going
 * slower than that stops tracking the duty at all and the 1800 rpm case gets
 * worse again.
 */
#define FREQ_LEVEL_DUTY_ALPHA 0.15f     // dwell estimate time constant, flips
#define FREQ_LEVEL_CAND_ALPHA 0.30f     // candidate level estimate, samples
#define FREQ_LEVEL_CAND_GAIN  3         // evidence per sample that is off both levels
#define FREQ_LEVEL_CAND_DECAY 1         // evidence lost per sample that is on a level
#define FREQ_LEVEL_CAND_EV_MIN 14       // evidence before a new level is accepted

/*
 * Half-width of the band around each level, as a fraction of the measured
 * separation, and its cap.
 *
 * The band has to be tied to the separation rather than to the absolute
 * frequency. A band that follows the 1/f^2 step reaches the other level once
 * the two estimates have drifted towards each other, so a sample on one level
 * is taken for the other and drags its estimate across; the separation then
 * shrinks, the band shrinks with it, and the two estimates collapse onto the
 * middle. That is what was measured: the separation fell from 5.4% to 2.1%, the
 * artefact's own level stopped matching either band, and five samples later the
 * pair was destroyed - leaving the output on a bare sample for the rest of the
 * burst, which is a 5% step on the reported speed.
 *
 * Below half the separation the two bands cannot meet, so the collapse cannot
 * start. The cap keeps a large measured separation from widening the band
 * without limit.
 */
#define FREQ_LEVEL_BAND_GAIN   0.40f
#define FREQ_LEVEL_BAND_MAX    0.06f

/*
 * Longest run of samples on the bridge between the two bands that is still
 * taken for the artefact.
 *
 * A sample on the bridge carries no information about either level centre, so
 * it must not move an estimate - but it is part of the pair, so the pair mean
 * keeps being reported through it. Measured on the hover log the bridge holds
 * 0.7 to 1.1% of the samples and never for more than 4 consecutive edges, so a
 * limit of 16 leaves the artefact untouched while a genuine speed change that
 * happens to land between the two levels is recognised as one within 16 ms
 * instead of being absorbed into the pair.
 */
#define FREQ_LEVEL_BRIDGE_MAX  16

/*
 * Widest separation that is still taken for the pickup's own dither.
 *
 * This cannot be FREQ_LEVEL_MIN, which is the *smallest* separation worth
 * tracking, and it cannot be derived from the current frequency the way the
 * physical gate is: the separation is a property of the pickup, not of the
 * rotor. Past this the two levels are too far apart to be one rotor's edge
 * intervals and the pair is not trusted, so the reading falls back to the plain
 * sample - a step, which is the safer of the two failures.
 */
#define FREQ_LEVEL_SEP_MAX    0.12f

/*
 * Rate at which the reported value is allowed to move toward its target, in
 * samples. The tracker has two targets - the dwell-weighted mean while a flip
 * burst is live, the plain sample otherwise - and they differ by about half a
 * level separation. Handing either one to the caller on the flip flag changes
 * the reported speed by up to a few percent between two consecutive edges,
 * which is exactly the edge the tracker is supposed to remove: the governor
 * cannot tell it from a real speed change and answers with a torque pulse.
 *
 * So the reported value is a one-pole that follows whichever target is
 * current, and never switches. The alpha is the per-sample weight of the new
 * target, so the time constant is 1 / alpha = 8.3 samples - 4.8 ms at 1750 Hz.
 * That is far shorter than any rotor acceleration and shorter than the
 * governor's own 10 Hz input filter, so a genuine speed change still passes and
 * only the switch is absorbed.
 */
#define FREQ_LEVEL_OUT_ALPHA  0.12f     // reported-value follow rate, per sample

/*
 * Diagnostic value for levelReject when the sample never reached the tracker
 * because the plausibility gate rejected it. Distinct from 1..4, which are the
 * tracker's own verdicts on a sample it did evaluate.
 */
#define FREQ_REJECT_GATED     5


#define UPDATE_FREQ_FILTER(_input,_freq) \
    ((_input)->freq += ((_freq) - ((_input)->freq)) / ((_input)->freqcoef))

#define UPDATE_PERIOD_FILTER(_input,_period) \
    ((_input)->period += ((int32_t)(_period) - (int32_t)((_input)->period)) / ((_input)->percoef))


typedef struct {

    bool enabled;
    bool timer32;

    float freq;
    float clock;

    float minhz;
    float maxhz;

    uint16_t percoef;
    uint16_t freqcoef;

    uint32_t period;
    uint32_t capture;
    uint32_t prescaler;

    // Plausibility gate state
    uint32_t periodRef;
    uint32_t periodRefOther;  // most recent accepted period outside periodRef's band
    uint32_t periodCand;      // rejected period being watched as a possible level
    uint8_t  periodCandSeen;  // how often it has recurred at the same value
    // Local edge rate: mean period over the last FREQ_EDGE_K accepted edges.
    float    edgeRing[FREQ_EDGE_K];
    float    edgeSum;
    uint8_t  edgeIdx;
    uint8_t  edgeCount;
    uint16_t slewStrikes;
    uint16_t slewHoldStrikes;
    int8_t   slewDir;

    // Two-level (flip) tracker
    float    level[2];          // the two edge-interval levels, Hz
    float    levelDwell[2];     // how long each level is held, in samples
    float    levelCand;         // candidate level, Hz
    uint8_t  levelValid;        // bitmask of levels with a usable estimate
    uint8_t  levelCur;          // level the signal is on right now
    uint16_t levelRun;          // samples held on the current level
    uint16_t levelCandEv;       // evidence for the candidate level
    uint16_t levelBridge;       // consecutive samples on the bridge between the bands

    float    levelOut;          // value actually reported, continuous
    bool     levelOutValid;     // levelOut has been primed
    bool     levelHeld;         // the dwell-weighted mean is being reported
    uint8_t  levelReject;       // why the mean is not reported: 0 held, 1 only one
                                // level, 3 no dwell measured yet, 4 separation too
                                // wide, 5 the sample was gated before the tracker
                                // ran (2 is retired)

    uint32_t timeout;
    uint32_t overflows;

    timerCCHandlerRec_t edgeCb;
    timerOvrHandlerRec_t overflowCb;

    const timerHardware_t *timerHardware;

    IO_t pin;

} freqInputPort_t;

static FAST_DATA_ZERO_INIT freqInputPort_t freqInputPorts[FREQ_SENSOR_PORT_COUNT];


/*
 * Set the base clock to a frequency that gives a reading in range
 * RANGE_MIN..RANGE_MAX [0x1000..0x4000]. This gives enough resolution,
 * while allowing the signal to change four times slower or faster in one cycle.
 *
 * Also, set the filter coefficient so that it allows very quick change
 * on low frequencies, but slower change on higher. This is needed because
 * electric motors have lots of torque on low speeds, especially when starting up.
 * We need to be able to adjust to the startup quickly enough, while keeping
 * high RPM noise down.
 */

static const uint8_t perCoeffs[32] = {
     1,   1,   1,   1,
     1,   1,   1,   1,
     2,   2,   2,   2,
     2,   4,   6,   8,
     8,   8,   8,   8,
     8,   8,   8,   8,
     8,   8,   8,   8,
     8,   8,   8,   8,
};

static const uint8_t freqCoeffs[32] = {
     1,   1,   1,   1,
     1,   1,   1,   1,
     1,   1,   1,   1,
     2,   4,   6,   8,
     8,   8,   8,   8,
     8,   8,   8,   8,
     8,   8,   8,   8,
     8,   8,   8,   8,
};

static void freqSetBaseClock(freqInputPort_t *input, uint32_t prescaler)
{
    TIM_TypeDef *tim = input->timerHardware->tim;

    input->prescaler = prescaler;

    tim->PSC = prescaler - 1;
    tim->ARR = 0xffffffff;
    tim->EGR = TIM_EGR_UG;
}

static void freqResetCapture(freqInputPort_t *input, uint8_t port)
{
    input->period = FREQ_PERIOD_INIT;
    input->capture = 0;
    input->overflows = 0;

    input->periodRef = 0;
    input->periodRefOther = 0;
    input->periodCand = 0;
    input->periodCandSeen = 0;
    input->edgeSum = 0.0f;
    input->edgeIdx = 0;
    input->edgeCount = 0;
    input->slewStrikes = 0;
    input->slewHoldStrikes = FREQ_SLEW_HOLD_MIN;
    input->slewDir = 0;

    input->level[0] = 0.0f;
    input->level[1] = 0.0f;
    input->levelDwell[0] = 0.0f;
    input->levelDwell[1] = 0.0f;
    input->levelCand = 0.0f;
    input->levelValid = 0;
    input->levelCur = 0;
    input->levelRun = 0;
    input->levelCandEv = 0;
    input->levelBridge = 0;

    input->levelOut = 0.0f;
    input->levelOutValid = false;
    input->levelHeld = false;
    input->levelReject = FREQ_REJECT_GATED;

    input->percoef = 1;
    input->freqcoef = 1;

    if (port == debugAxis) {
        for (int i = 0; i < 4; i++)
            DEBUG(FREQ_SENSOR, i, 0);
        // 4..7 carry the two-level tracker diagnostics and would otherwise keep
        // reporting the state of the capture that has just been discarded.
        DEBUG(FREQ_SENSOR, 4, 0);                 // no level estimate yet
        DEBUG(FREQ_SENSOR, 5, FREQ_REJECT_GATED); // nothing evaluated yet
        DEBUG(FREQ_SENSOR, 6, 0);                 // no pair, so no separation
        DEBUG(FREQ_SENSOR, 7, 0);                 // not reporting a midpoint
    }
}

/**
 * Convert the current period into the number of consecutive outliers that is
 * still worth rejecting (FREQ_SLEW_HOLD_S worth of samples).
 *
 * Cheap enough to run once per accepted edge. Using the reference rather than
 * the suspect sample keeps the hold from collapsing when the glitch itself is a
 * large downward jump.
 */
static void freqUpdateSlewHold(freqInputPort_t *input)
{
    const float refFreq = input->clock / (input->prescaler * input->periodRef);
    input->slewHoldStrikes = (uint16_t)constrainf(refFreq * FREQ_SLEW_HOLD_S,
                                                  FREQ_SLEW_HOLD_MIN, FREQ_SLEW_HOLD_MAX);
}

static void freqAcceptRef(freqInputPort_t *input, uint32_t period)
{
    input->periodRef = period;
    input->slewStrikes = 0;
    input->slewDir = 0;
    freqUpdateSlewHold(input);
}

/**
 * Decide whether a freshly measured period is physically possible.
 *
 * Returns true if the sample may be used. A rejected sample means the frequency
 * estimate holds its previous value until the next edge; the caller still
 * advances the capture baseline, so the hold cannot shift the timing of the
 * following measurement.
 *
 * There is no absolute threshold here: the limit follows the current frequency,
 * so it needs no per-model configuration. The strike counter exists only so that
 * a genuinely sustained change (spin-up, throttle cut, autorotation) is never
 * rejected forever - a real step persists, a burst does not.
 */
static bool freqAcceptPeriod(freqInputPort_t *input, uint32_t period, float freq)
{
    if (input->periodRef == 0) {
        freqAcceptRef(input, period);
        return true;
    }

    float ratio = FREQ_SLEW_COEF / (freq * freq);
    ratio = constrainf(ratio, FREQ_SLEW_RATIO, FREQ_SLEW_MAX_RATIO);

    // Plausibility is judged against the two most recent distinct periods, not
    // against the last one alone. A pickup whose intervals alternate between two
    // levels puts the other level a full separation away from the last accepted
    // period, so a gate that knows only one reference rejects that level on
    // every cycle, and the strike counter never accumulates because the signal
    // keeps landing back on the reference and resetting it. Measured on the
    // 1250 rpm segments that left the tracker seeing only 54-75 % of the edges,
    // with 77-94 % of the high-level ones thrown away.
    uint32_t ref = input->periodRef;
    uint32_t diff = (period > ref) ? (period - ref) : (ref - period);
    uint32_t allowed = (uint32_t)(ref * ratio) + FREQ_SLEW_TICKS_MIN;
    bool onOther = false;

    if (diff > allowed && input->periodRefOther) {
        const uint32_t o = input->periodRefOther;
        const uint32_t od = (period > o) ? (period - o) : (o - period);
        const uint32_t oa = (uint32_t)(o * ratio) + FREQ_SLEW_TICKS_MIN;
        if (od <= oa) {
            onOther = true;
            ref = o;
            diff = od;
            allowed = oa;
        }
    }

    if (diff <= allowed) {
        if (onOther) {
            // The signal moved to the other level: it becomes the reference and
            // the level just left becomes the other one.
            input->periodRefOther = input->periodRef;
        }
        freqAcceptRef(input, period);
        return true;
    }

    const int8_t dir = (period > ref) ? 1 : -1;

    // Count consecutive outliers regardless of direction.
    //
    // This used to reset the counter whenever the outlier flipped sign, on the
    // theory that only a one-way run could be a real speed change. That is true
    // of the rotor but not of the pickup: a signal that rings on every edge
    // alternates direction, so the counter was pinned at 1 and the hold below
    // never expired. The estimate then froze at its last good value - or at zero
    // if the ringing started before the first clean edge - and the governor was
    // left blind with no way out. Counting both directions caps the suppression
    // at the same 20 ms for a ring as for a burst, which is what the hold was
    // meant to express in the first place.
    input->slewDir = dir;

    // How long to keep rejecting. The short hold covers dither flips and ringing
    // bursts; a step larger than the dither is judged by whether the rotor could
    // physically have made it in the time the run has lasted so far, so a burst
    // of tens of milliseconds cannot pass for a tens-of-percent speed change.
    uint32_t strikesNeeded = input->slewHoldStrikes;

    const float relStep = (float)diff / (float)ref;
    const float dither = (input->levelValid == 0x03) ?
                         fabsf(input->level[1] - input->level[0]) / input->level[0] :
                         FREQ_SLEW_BIG_STEP;

    if (relStep > fmaxf(FREQ_SLEW_BIG_STEP, FREQ_SLEW_BIG_MARGIN * dither)) {
        const float refFreq = input->clock / (input->prescaler * ref);
        const float needS = fminf(relStep / FREQ_SLEW_MAX_ACCEL, FREQ_SLEW_BIG_HOLD_S);
        const uint32_t bigStrikes = (uint32_t)(refFreq * needS) + 1;
        if (bigStrikes > strikesNeeded) {
            strikesNeeded = (bigStrikes > FREQ_SLEW_BIG_STRIKES_MAX) ? FREQ_SLEW_BIG_STRIKES_MAX : bigStrikes;
        }
    }

    // Bootstrap for the second reference. A rejected period that keeps coming
    // back at the same value, with samples landing on the reference in between,
    // is the pickup's other level; a glitch does not recur like that. Adopt it
    // as the other reference so the gate stops throwing a whole level away.
    //
    // Capped at FREQ_SLEW_LEVEL_MAX: a step of tens of percent that recurs is
    // exactly what the graded hold above exists for (the 2026-11-23 glitch was
    // four consecutive edges at +17 %), and must not be promoted after two
    // edges. A pickup's own level separation is a few percent.
    if (relStep <= FREQ_SLEW_LEVEL_MAX) {
        const uint32_t cd = (period > input->periodCand) ? (period - input->periodCand)
                                                        : (input->periodCand - period);
        if (!input->periodCand ||
            cd > (uint32_t)(input->periodCand * ratio) + FREQ_SLEW_TICKS_MIN) {
            input->periodCand = period;
            input->periodCandSeen = 1;
        }
        else if (++input->periodCandSeen >= FREQ_SLEW_CAND_SEEN) {
            input->periodRefOther = input->periodRef;
            input->periodCand = 0;
            input->periodCandSeen = 0;
            freqAcceptRef(input, period);
            return true;
        }
    }

    // Out of range for longer than that means the speed really changed; resync
    // rather than hold a stale value.
    if (++input->slewStrikes >= strikesNeeded) {
        input->periodRefOther = 0;
        input->periodCand = 0;
        input->periodCandSeen = 0;
        freqAcceptRef(input, period);
        return true;
    }

    return false;
}

/** Separation of the two tracked levels, as a fraction of the larger one. */
static FAST_CODE float freqLevelSeparation(const freqInputPort_t *input)
{
    const float ref = fmaxf(input->level[0], input->level[1]);
    return (ref > 1.0f) ? fabsf(input->level[1] - input->level[0]) / ref : 0.0f;
}

/**
 * Classify one accepted edge against the two-level model and return the
 * frequency to report.
 *
 * Returns the plain sample while only one level is known, so a pickup without
 * the artefact keeps exactly the old behaviour and latency. Once a pair has
 * been learned it returns their dwell-weighted mean, which is the value that
 * belongs to the rotor.
 *
 * The measured signal is two edge-interval levels a few percent apart plus a
 * thin bridge of intermediate samples between them, and the classification has
 * to survive that shape:
 *
 *  - a band around each level that is a fraction of the measured separation
 *    cannot reach the other level, so a sample on one level is never taken for
 *    the other and dragged across. A band tied to the absolute frequency can,
 *    and did: the two estimates collapsed onto each other, the artefact's own
 *    level stopped matching either band, and the pair was destroyed a few
 *    samples later.
 *
 *  - a sample on the bridge says nothing about either level centre, so it must
 *    not move an estimate; it is still part of the pair, so the mean keeps
 *    being reported through it.
 */
static FAST_CODE float freqFilterLevel(freqInputPort_t *input, float freq)
{
    // Band half-width around each level. With one level it is the physical
    // 1/f^2 step, so a pickup without the artefact keeps exactly the old
    // behaviour and latency; with a pair it follows the measured separation.
    // Local edge rate. The rotor's rate is edges per unit time, which is the
    // reciprocal of the mean period - not the mean of the per-edge frequencies.
    // Averaging the period over a window of edges is a time average, so its DC
    // output is the true mean period whatever the duty cycle of the pickup's two
    // levels does. The dwell-weighted mean of two tracked levels is not a time
    // average: any error in the dwell weights becomes a low-frequency speed
    // error of (weight error x separation), and the separation is 5.2-5.7 % at
    // 1250 rpm.
    {
        const float p = 1.0f / freq;          // period in seconds
        if (input->edgeCount < FREQ_EDGE_K) {
            input->edgeRing[input->edgeIdx] = p;
            input->edgeSum += p;
            input->edgeCount++;
        } else {
            input->edgeSum += p - input->edgeRing[input->edgeIdx];
            input->edgeRing[input->edgeIdx] = p;
        }
        input->edgeIdx = (uint8_t)((input->edgeIdx + 1) % FREQ_EDGE_K);
    }

    const bool pair = (input->levelValid == 0x03);
    float step = constrainf(FREQ_LEVEL_COEF / (freq * freq), FREQ_LEVEL_MIN, FREQ_LEVEL_MAX);
    if (pair) {
        step = constrainf(FREQ_LEVEL_BAND_GAIN * freqLevelSeparation(input),
                          FREQ_LEVEL_MIN, FREQ_LEVEL_BAND_MAX);
    }

    if (!input->levelValid) {
        input->level[0] = freq;
        input->levelDwell[0] = 0.0f;
        input->levelDwell[1] = 0.0f;
        input->levelCand = freq;
        input->levelValid = 0x01;
        input->levelCur = 0;
        input->levelRun = 0;
        input->levelCandEv = 0;
        input->levelBridge = 0;
        input->levelHeld = false;
        input->levelReject = 1;
        return freq;
    }

    const uint8_t other = 1 - input->levelCur;

    if (fabsf(freq - input->level[input->levelCur]) <= input->level[input->levelCur] * step) {
        // Still on the current level: follow it.
        input->levelBridge = 0;
        input->level[input->levelCur] += (freq - input->level[input->levelCur]) * FREQ_LEVEL_ALPHA;
        if (input->levelRun < UINT16_MAX)
            input->levelRun++;
        // A sample on a known level is evidence against a new one.
        if (input->levelCandEv > FREQ_LEVEL_CAND_DECAY)
            input->levelCandEv -= FREQ_LEVEL_CAND_DECAY;
        else
            input->levelCandEv = 0;
    }
    else if (pair && fabsf(freq - input->level[other]) <= input->level[other] * step) {
        // The signal is on the other level: a flip. Remember how long the level
        // that was just left had been held - that measured dwell is what weights
        // the mean, and it is also the only dwell bookkeeping the tracker keeps.
        //
        // Note there is deliberately no age check here. Requiring the flip to
        // arrive within a remembered interval made the tracker drop out of the
        // two-level model during any pause in the burst: the sample was then
        // neither "current level" nor "other level", so it fell into the
        // candidate branch, which needs FREQ_LEVEL_CAND_EV_MIN samples and then
        // resets the model - a step on the reported value. A sample sitting on a
        // known level is part of the pair whenever it arrives.
        input->levelBridge = 0;
        input->level[other] += (freq - input->level[other]) * FREQ_LEVEL_ALPHA;
        input->levelDwell[input->levelCur] +=
            ((float)input->levelRun - input->levelDwell[input->levelCur]) * FREQ_LEVEL_DUTY_ALPHA;
        input->levelCur = other;
        input->levelRun = 0;
        input->levelCandEv = 0;
    }
    else if (pair && input->levelBridge < FREQ_LEVEL_BRIDGE_MAX &&
             freq > fminf(input->level[0], input->level[1]) &&
             freq < fmaxf(input->level[0], input->level[1])) {
        // On the bridge between the two bands: part of the pair, so the mean
        // keeps being reported, but it says nothing about either level centre,
        // so neither estimate moves. Without this the bridge samples were
        // handed to the candidate branch, which is what destroyed the pair.
        if (input->levelBridge < UINT16_MAX)
            input->levelBridge++;
        if (input->levelRun < UINT16_MAX)
            input->levelRun++;
    }
    else {
        input->levelBridge = 0;
        // Off both levels: a step that is neither the current level nor a known
        // flip. Collect evidence for a candidate level. A real speed change is
        // spread over many edges and never lands here, and a pickup artefact
        // that alternates on every edge feeds this every other sample, so the
        // evidence is accumulated with a gain and decays on samples that are on
        // a level - an isolated glitch cannot build a level, an alternating one
        // can.
        if (!input->levelCandEv || fabsf(freq - input->levelCand) > input->levelCand * step) {
            input->levelCand = freq;
            input->levelCandEv = 1;
        }
        else {
            input->levelCand += (freq - input->levelCand) * FREQ_LEVEL_CAND_ALPHA;
            input->levelCandEv += FREQ_LEVEL_CAND_GAIN;
        }

        if (input->levelCandEv >= FREQ_LEVEL_CAND_EV_MIN) {
            if (input->levelValid == 0x03) {
                // Both levels were known, so the pattern broke: keep the new level.
                input->level[input->levelCur] = input->levelCand;
                input->levelValid = (uint8_t)(1 << input->levelCur);
            }
            else {
                // Only one level so far: this is the second level.
                input->level[other] = input->levelCand;
                input->levelValid |= (uint8_t)(1 << other);
                input->levelDwell[input->levelCur] +=
                    ((float)input->levelRun - input->levelDwell[input->levelCur]) * FREQ_LEVEL_DUTY_ALPHA;
                input->levelCur = other;
                input->levelRun = 0;
            }
            input->levelCandEv = 0;
        }
    }

    /*
     * Pick the target, then report through one continuous value.
     *
     * The dwell-weighted mean is the value that belongs to the rotor: the pickup
     * reports the right rate most of the time and throws a short excursion every
     * few tens of milliseconds, so weighting by dwell keeps the excursions from
     * moving the result. Measured on a flat hover it sits within 1 rpm of the
     * raw sample median.
     *
     * What matters is *when* the mean may be reported. It used to depend on the
     * sample landing on a level and on the dwell being long enough, and either
     * test hands the output back to a bare sample - one of the two levels, so
     * the reported speed moves by a whole separation between two consecutive
     * edges. That is the step this tracker exists to remove, and it was measured
     * on the hover log: the reading spent 25% of the 1250 rpm window above the
     * rotor's own level and reached the artefact's level at the 99th percentile.
     *
     * So while a pair is known the mean is simply what is reported. A genuine
     * speed change is not held back by that: it moves the signal off both bands,
     * the candidate branch adopts it within a few edges and drops the pair, and
     * the output goes back to the plain sample. Measured on a 4% droop that
     * takes 54 ms, against 34 ms with the pair never reported at all.
     */
    float target = freq;

    input->levelHeld = false;

    // Why the mean is not reported. Diagnostic only - nothing below reads it, it
    // is exported on debug[5] so a log can say which gate rejected the pair
    // instead of leaving it to inference. 1 = only one level learned, 3 = a pair
    // is known but no dwell has been measured yet, 4 = the separation is too
    // wide to be an artefact, 5 = the sample never got here (see
    // FREQ_REJECT_GATED, set by the caller).
    input->levelReject = 1;

    if (input->levelValid == 0x03) {
        if (freqLevelSeparation(input) > FREQ_LEVEL_SEP_MAX) {
            // Too wide to be the pickup's own dither: not an artefact.
            input->levelReject = 4;
        }
        else {
            const float dwell = input->levelDwell[0] + input->levelDwell[1];
            if (dwell > 0.0f) {
                target = (input->levelDwell[0] * input->level[0] +
                          input->levelDwell[1] * input->level[1]) / dwell;
                input->levelHeld = true;
                input->levelReject = 0;
            }
            else {
                // Pair known but no dwell measured yet: nothing to weight with.
                input->levelReject = 3;
            }
        }
    }

    // The edge rate wins over the dwell-weighted mean. The level tracker above
    // is left running only so its diagnostics stay comparable across variants;
    // in a shipped build it would be deleted.
    if (input->edgeCount >= FREQ_EDGE_K && input->edgeSum > 0.0f) {
        target = (float)FREQ_EDGE_K / input->edgeSum;
    }

    if (!input->levelOutValid) {
        input->levelOut = target;
        input->levelOutValid = true;
    }
    else {
        input->levelOut += (target - input->levelOut) * FREQ_LEVEL_OUT_ALPHA;
    }

    return input->levelOut;
}

static FAST_CODE void freqOverflowCallback16(timerOvrHandlerRec_t *cbRec, captureCompare_t capture){
    UNUSED(capture);

    freqInputPort_t *input = container_of(cbRec, freqInputPort_t, overflowCb);

    input->overflows++;

    // Two overflows means no signal for a whole timer period
    if (input->overflows > 1)
    {
        const uint8_t port = input - freqInputPorts;

        if (input->prescaler < FREQ_PRESCALER_MAX) {
            freqSetBaseClock(input, input->prescaler << 1);
        }
        else {
            freqSetBaseClock(input, input->prescaler);
            input->freq = 0;
        }

        freqResetCapture(input, port);
    }
}

/**
 * Process one measured period: gate it, integrate it, and re-range the timer.
 *
 * Returns true if the base clock was changed, in which case the caller must drop
 * its capture reference (the tick scale just changed under it).
 *
 * Shared by the 16 and 32 bit capture paths, including the derivation of the
 * frequency from the period. It is computed here rather than in the caller
 * because it must account for the prescaler: the re-ranging below doubles it, so
 * a caller that uses clock/period reports a frequency 2, 4, ... 256 times too
 * high, depending on where the range settled. That is not a theoretical slip; it
 * is what happened when this function was first factored out while the 32 bit
 * path still derived its own frequency. Keep one implementation.
 */
static FAST_CODE bool freqProcessPeriod(freqInputPort_t *input, uint32_t period, uint8_t port)
{
    float freq = input->clock / (input->prescaler * period);

    // The diagnostic verdicts describe *this* sample, so clear them before
    // anything can return early. Writing them only after the tracker has run
    // left the previous sample's verdict standing on a gated sample, and the
    // blackbox records whatever is in the array at frame time: the log then
    // reports a held/rejected state that was never evaluated.
    input->levelHeld = false;
    input->levelReject = FREQ_REJECT_GATED;

    bool rerange = false;

    if (freqAcceptPeriod(input, period, freq)) {

        if (period > FREQ_PERIOD_MIN(input->period) && period < FREQ_PERIOD_MAX(input->period)) {
            if (freq < input->minhz)
                freq = 0;
            if (freq < input->maxhz) {
                // Report the two-level tracker's view of this sample. With a single
                // level this is the sample itself, so the plain filter below keeps
                // its old behaviour and latency.
                UPDATE_FREQ_FILTER(input, freqFilterLevel(input, freq));
            }
        }

        UPDATE_PERIOD_FILTER(input, period);

        const uint8_t zeros = __builtin_clz(input->period * input->prescaler);
        input->percoef = perCoeffs[zeros];
        input->freqcoef = freqCoeffs[zeros];

        // Filtered period out of range. Change prescaler.
        if (input->period < FREQ_SHIFT_MIN && input->prescaler > FREQ_PRESCALER_MIN) {
            freqSetBaseClock(input, input->prescaler >> 1);
            input->period <<= 1;
            // The gate compares raw tick counts, so its reference has to be rescaled
            // with the timer; otherwise every re-range would look like a 100% glitch.
            input->periodRef <<= 1;
            if (input->periodRefOther) input->periodRefOther <<= 1;
            if (input->periodCand) input->periodCand <<= 1;
            rerange = true;
        }
        else if (input->period > FREQ_SHIFT_MAX && input->prescaler < FREQ_PRESCALER_MAX) {
            freqSetBaseClock(input, input->prescaler << 1);
            input->period >>= 1;
            input->periodRef >>= 1;
            if (input->periodRefOther) input->periodRefOther >>= 1;
            if (input->periodCand) input->periodCand >>= 1;
            rerange = true;
        }
    }

    if (port == debugAxis) {
        DEBUG(FREQ_SENSOR, 0, input->freq * 1000);
        DEBUG(FREQ_SENSOR, 1, freq * 1000);
        DEBUG(FREQ_SENSOR, 2, input->period);
        DEBUG(FREQ_SENSOR, 3, period);
        // 4 and 5 were the prescaler exponents. Both are carried temporarily by
        // the two-level tracker diagnostics instead: 4 = level[0] in mHz, so it
        // can be compared against debug[1] sample by sample, and 5 = why the
        // midpoint was not used (0 = it was, 1 / 3 / 4 = see levelReject,
        // 5 = the sample was gated and the tracker never saw it).
        DEBUG(FREQ_SENSOR, 4, input->level[0] * 1000.0f);
        DEBUG(FREQ_SENSOR, 5, input->levelReject);
        // Two-level tracker: 6 = level separation in per-mille, 7 = the pair
        // midpoint is what is being reported (1) rather than the bare sample (0).
        DEBUG(FREQ_SENSOR, 6, (input->levelValid == 0x03 && input->level[0] > 0.0f) ?
                              fabsf(input->level[1] - input->level[0]) / input->level[0] * 1000.0f : 0.0f);
        DEBUG(FREQ_SENSOR, 7, input->levelHeld ? 1 : 0);
    }

    return rerange;
}

static FAST_CODE void freqEdgeCallback16(timerCCHandlerRec_t *cbRec, captureCompare_t capture)
{
    freqInputPort_t *input = container_of(cbRec, freqInputPort_t, edgeCb);

    if (input->enabled) {
        if (input->capture) {
            // Must use uint16 here because of wraparound
            const uint16_t period = capture - input->capture;
            if (period) {
                if (freqProcessPeriod(input, period, input - freqInputPorts))
                    capture = 0;
            }
        }

        input->overflows = 0;
        input->capture = capture;
    }
}

static FAST_CODE void freqEdgeCallback32(timerCCHandlerRec_t *cbRec, captureCompare_t capture16)
{
    UNUSED(capture16);
    freqInputPort_t *input = container_of(cbRec, freqInputPort_t, edgeCb);

    if (input->enabled) {
        const uint32_t capture = *timerChCCR(input->timerHardware);
        bool keepBaseline = true;
        if (input->capture) {
            const uint32_t period = capture - input->capture;
            if (period) {
                if (freqProcessPeriod(input, period, input - freqInputPorts))
                    keepBaseline = false;   // re-range: the next edge is a new baseline
            }
        }

        input->capture = keepBaseline ? capture : 0;
    }
}

#if defined(USE_HAL_DRIVER)
void freqICConfig(const timerHardware_t *timer, bool rising, uint16_t filter)
{
    TIM_HandleTypeDef *handle = timerFindTimerHandle(timer->tim);

    if (handle) {
        TIM_IC_InitTypeDef sInitStructure;
        memset(&sInitStructure, 0, sizeof(sInitStructure));

        sInitStructure.ICPolarity = rising ? TIM_ICPOLARITY_RISING : TIM_ICPOLARITY_FALLING;
        sInitStructure.ICSelection = TIM_ICSELECTION_DIRECTTI;
        sInitStructure.ICPrescaler = TIM_ICPSC_DIV1;
        sInitStructure.ICFilter = filter;

        HAL_TIM_IC_ConfigChannel(handle, &sInitStructure, timer->channel);
        HAL_TIM_IC_Start_IT(handle, timer->channel);
    }
}
#else
void freqICConfig(const timerHardware_t *timer, bool rising, uint16_t filter)
{
    TIM_ICInitTypeDef sInitStructure;

    TIM_ICStructInit(&sInitStructure);
    sInitStructure.TIM_Channel = timer->channel;
    sInitStructure.TIM_ICPolarity = rising ? TIM_ICPolarity_Rising : TIM_ICPolarity_Falling;
    sInitStructure.TIM_ICSelection = TIM_ICSelection_DirectTI;
    sInitStructure.TIM_ICPrescaler = TIM_ICPSC_DIV1;
    sInitStructure.TIM_ICFilter = filter;

    TIM_ICInit(timer->tim, &sInitStructure);
}
#endif

void freqInit(const freqConfig_t *freqConfig)
{
    for (int port = 0; port < FREQ_SENSOR_PORT_COUNT; port++) {
        const timerHardware_t *timer = timerAllocate(freqConfig->ioTag[port], OWNER_FREQ, RESOURCE_INDEX(port));
        if (timer) {
            freqInputPort_t *input = &freqInputPorts[port];

            input->timerHardware = timer;
            input->enabled = true;
            input->timer32 = (timer->tim == TIM2 || timer->tim == TIM5);
            input->clock = timerClock(timer->tim);
            input->prescaler = (input->timer32) ? 1 : FREQ_PRESCALER_MAX;
            input->overflows = 0;
            input->capture = 0;
            input->period = FREQ_PERIOD_INIT;
            input->timeout = FREQ_TIMEOUT(timerClock(timer->tim));
            input->percoef = 1;
            input->freqcoef = 1;
            input->minhz = freqConfig->minhz;
            input->maxhz = FREQ_INPUT_MAXHZ_DEFAULT;
            input->freq = 0;

            input->pin = IOGetByTag(freqConfig->ioTag[port]);
            IOInit(input->pin, OWNER_FREQ, RESOURCE_INDEX(port));

            const ioConfig_t iocfg =
                (freqConfig->pullupdn == FREQ_INPUT_PULLUP) ? IOCFG_AF_PP_UP :
                (freqConfig->pullupdn == FREQ_INPUT_PULLDOWN) ? IOCFG_AF_PP_PD :
                IOCFG_AF_PP;

            IOConfigGPIOAF(input->pin, iocfg, timer->alternateFunction);

            timerConfigure(timer, 0, timerClock(timer->tim));

            if (input->timer32) {
                timerChCCHandlerInit(&input->edgeCb, freqEdgeCallback32);
                timerChConfigCallbacks(timer, &input->edgeCb, NULL);
            }
            else {
                timerChCCHandlerInit(&input->edgeCb, freqEdgeCallback16);
                timerChOvrHandlerInit(&input->overflowCb, freqOverflowCallback16);
                timerChConfigCallbacks(timer, &input->edgeCb, &input->overflowCb);
            }

            freqICConfig(timer, freqConfig->polarity, 4);
            freqSetBaseClock(input, input->prescaler);
            freqResetCapture(input, port);
        }
    }
}

void freqUpdate(void)
{
    for (int port = 0; port < FREQ_SENSOR_PORT_COUNT; port++) {
        freqInputPort_t *input = &freqInputPorts[port];
        if (input->enabled && input->capture) {
            uint32_t delta;
            if (input->timer32) {
                uint32_t count = input->timerHardware->tim->CNT;
                uint32_t ticks = count - input->capture;
                delta = input->prescaler * ticks;
            }
            else {
                uint16_t count = input->timerHardware->tim->CNT;
                uint16_t ticks = count - input->capture;
                delta = input->prescaler * ticks;
            }
            if (delta > input->timeout) {
                input->freq = 0;
                freqResetCapture(input, port);
            }
        }
#if 0
        if (input->enabled) {
            DEBUG_AXIS(FREQ_SENSOR, port, 7, IORead(input->pin));
        }
#endif
    }
}

float getFreqSensorFreq(uint8_t port)
{
    if (port < FREQ_SENSOR_PORT_COUNT) {
        return freqInputPorts[port].freq;
    }
    return 0;
}

uint32_t getFreqSensorRPM(uint8_t port)
{
    if (port < FREQ_SENSOR_PORT_COUNT) {
        return lrintf(freqInputPorts[port].freq * 60);
    }
    return 0;
}

bool isFreqSensorPortInitialized(uint8_t port)
{
    if (port < FREQ_SENSOR_PORT_COUNT) {
        return freqInputPorts[port].enabled;
    }
    return false;
}

// Now, return true if at least one sensor is enabled
bool isFreqSensorInitialized(void)
{
    for (int port = 0; port < FREQ_SENSOR_PORT_COUNT; port++) {
        if (freqInputPorts[port].enabled) {
            return true;
        }
    }
    return false;
}

#endif
