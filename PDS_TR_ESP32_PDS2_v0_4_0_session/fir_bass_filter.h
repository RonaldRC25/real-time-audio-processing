#pragma once
#include <Arduino.h>

// PDS-TR: Butterworth low-pass for bass isolation
// Fs = 16000 Hz, fc = 350 Hz, order = 4
// 2 SOS biquads, float32, Direct Form II Transposed.
namespace PDSBassFilter {
constexpr uint32_t SAMPLE_RATE_HZ = 16000;
constexpr float CUTOFF_HZ = 350.0f;
constexpr uint8_t ORDER = 4;
constexpr size_t NUM_SECTIONS = 2;

struct BiquadCoeffs {
    float b0, b1, b2, a1, a2;
};

static const BiquadCoeffs COEFFS[NUM_SECTIONS] = {
    {1.8752829218e-05f, 3.7505658436e-05f, 1.8752829218e-05f, -1.7585378618e+00f, 7.7527992235e-01f},
    {1.0000000000e+00f, 2.0000000000e+00f, 1.0000000000e+00f, -1.8824380255e+00f, 9.0035967056e-01f}
};

class ButterworthLowPass {
public:
    ButterworthLowPass() { reset(); }

    void reset() {
        for (size_t i = 0; i < NUM_SECTIONS; ++i) {
            z1_[i] = 0.0f;
            z2_[i] = 0.0f;
        }
    }

    float process(float x) {
        float y = x;
        for (size_t i = 0; i < NUM_SECTIONS; ++i) {
            const auto &c = COEFFS[i];
            const float out = c.b0 * y + z1_[i];
            z1_[i] = c.b1 * y - c.a1 * out + z2_[i];
            z2_[i] = c.b2 * y - c.a2 * out;
            y = out;
        }
        return y;
    }

private:
    float z1_[NUM_SECTIONS];
    float z2_[NUM_SECTIONS];
};
} // namespace PDSBassFilter
