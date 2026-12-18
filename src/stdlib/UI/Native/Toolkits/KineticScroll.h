/* btrc-native-justification: abi — shared by the GTK and Qt toolkit modules, which build only native sources. */
#ifndef BTRC_TOOLKIT_KINETIC_SCROLL_H
#define BTRC_TOOLKIT_KINETIC_SCROLL_H
/* Momentum after a touchpad scroll, for the Linux toolkit modules. Neither
 * GTK nor Qt Widgets sends the scrolling that goes on after the fingers
 * lift: each scrolled widget animates it itself. BTRC's views take it as
 * the stream of momentum events macOS sends, so a module makes that stream
 * here from the fingers' last velocity, one step per frame, slowing as the
 * system's kinetic scrolling does.
 *
 * Wheel phases are BtrcShimScrollPhase values (Shim.h). Builds as C11 and
 * C++20. */
#include <math.h>
#include <stdbool.h>

/* How quickly the motion dies away, and the speed in points per second
 * below which it has stopped. */
#define BTRC_KINETIC_TIME_CONSTANT 0.325
#define BTRC_KINETIC_STOP_SPEED 20.0
/* Fingers' motion older than this says nothing about their speed at lift. */
#define BTRC_KINETIC_SAMPLE_WINDOW 0.1

typedef struct BtrcKineticScroll {
	/* Points per second, in the shim's wheel directions. */
	double velocityX;
	double velocityY;
	/* Seconds of the last step, or of the lift before the first. */
	double last;
	/* 0 idle, 1 begun (the next step says so), 2 changing. */
	int state;
	/* The fingers' recent motion: when it was and how far, in points. */
	double sampleTime[8];
	double sampleX[8];
	double sampleY[8];
	int samples;
} BtrcKineticScroll;

/* The fingers touched down: what moved before is forgotten. */
static inline void btrcKineticBegin(BtrcKineticScroll* kinetic) { kinetic->samples = 0; }

/* The fingers moved by (dx, dy) points at `now` seconds. */
static inline void btrcKineticNote(BtrcKineticScroll* kinetic, double now, double dx, double dy) {
	if (kinetic->samples == 8) {
		for (int index = 1; index < 8; index++) {
			kinetic->sampleTime[index - 1] = kinetic->sampleTime[index];
			kinetic->sampleX[index - 1] = kinetic->sampleX[index];
			kinetic->sampleY[index - 1] = kinetic->sampleY[index];
		}
		kinetic->samples = 7;
	}
	kinetic->sampleTime[kinetic->samples] = now;
	kinetic->sampleX[kinetic->samples] = dx;
	kinetic->sampleY[kinetic->samples] = dy;
	kinetic->samples++;
}

/* The fingers lifted at `now`. With `known` the velocity is the toolkit's
 * (points per second); otherwise it is the fingers' recent motion. True
 * when there is momentum to step. */
static inline bool btrcKineticRelease(BtrcKineticScroll* kinetic, double now, bool known, double velocityX, double velocityY) {
	if (!known) {
		double sumX = 0.0;
		double sumY = 0.0;
		double first = now;
		for (int index = 0; index < kinetic->samples; index++) {
			if (now - kinetic->sampleTime[index] > BTRC_KINETIC_SAMPLE_WINDOW) { continue; }
			if (kinetic->sampleTime[index] < first) { first = kinetic->sampleTime[index]; }
			sumX += kinetic->sampleX[index];
			sumY += kinetic->sampleY[index];
		}
		/* A single sample spans one frame of motion. */
		double span = now - first > 0.008 ? now - first : 0.008;
		velocityX = sumX / span;
		velocityY = sumY / span;
	}
	kinetic->samples = 0;
	kinetic->velocityX = velocityX;
	kinetic->velocityY = velocityY;
	kinetic->last = now;
	kinetic->state = hypot(velocityX, velocityY) >= BTRC_KINETIC_STOP_SPEED ? 1 : 0;
	return kinetic->state != 0;
}

static inline bool btrcKineticActive(const BtrcKineticScroll* kinetic) { return kinetic->state != 0; }

/* Stops the momentum; true when it was going, and an end is then owed. */
static inline bool btrcKineticStop(BtrcKineticScroll* kinetic) {
	bool going = kinetic->state == 2;
	kinetic->state = 0;
	return going;
}

/* One step at `now`: the distance moved since the last, and its momentum
 * phase (began, changed, or ended with no distance). Idle answers none. */
static inline int btrcKineticStep(BtrcKineticScroll* kinetic, double now, double* dx, double* dy) {
	*dx = 0.0;
	*dy = 0.0;
	if (kinetic->state == 0) { return 0; }
	double elapsed = now - kinetic->last;
	if (elapsed < 0.0) { elapsed = 0.0; }
	double decay = exp(-elapsed / BTRC_KINETIC_TIME_CONSTANT);
	*dx = kinetic->velocityX * BTRC_KINETIC_TIME_CONSTANT * (1.0 - decay);
	*dy = kinetic->velocityY * BTRC_KINETIC_TIME_CONSTANT * (1.0 - decay);
	kinetic->velocityX *= decay;
	kinetic->velocityY *= decay;
	kinetic->last = now;
	if (kinetic->state == 1) {
		kinetic->state = 2;
		return 1;
	}
	if (hypot(kinetic->velocityX, kinetic->velocityY) < BTRC_KINETIC_STOP_SPEED) {
		kinetic->state = 0;
		*dx = 0.0;
		*dy = 0.0;
		return 3;
	}
	return 2;
}
#endif
