#pragma once
#include <Arduino.h>

// FIR antialias PDS-TR
// Fs entrada: 32000 Hz; decimacion: 2; salida: 16000 Hz
// 81 coeficientes, orden 80, ventana Kaiser.
// Generado desde la simulacion Python; verificar con pruebas en hardware.
namespace PDSAntialias {
constexpr uint32_t FS_IN_HZ = 32000;
constexpr uint32_t FS_OUT_HZ = 16000;
constexpr uint8_t DECIMATION = 2;
constexpr size_t NUM_TAPS = 81;
constexpr size_t GROUP_DELAY_SAMPLES = 40;
constexpr float GROUP_DELAY_MS = 1.25f;

static const float COEFFS[NUM_TAPS] = {
    6.209579420025e-05f,
    -2.048642509133e-04f,
    -2.107020095705e-04f,
    2.982889473219e-04f,
    4.798851317190e-04f,
    -3.135624269957e-04f,
    -8.759140717240e-04f,
    1.651585032757e-04f,
    1.366947108186e-03f,
    2.409825173832e-04f,
    -1.870767552596e-03f,
    -9.868506884992e-04f,
    2.249565862418e-03f,
    2.116162822509e-03f,
    -2.315045473339e-03f,
    -3.606436804414e-03f,
    1.845560499175e-03f,
    5.344274990504e-03f,
    -6.147258845630e-04f,
    -7.108752780366e-03f,
    -1.571614326129e-03f,
    8.566353522024e-03f,
    4.835481964875e-03f,
    -9.277764217542e-03f,
    -9.190856615800e-03f,
    8.711630509180e-03f,
    1.451898394531e-02f,
    -6.251646323317e-03f,
    -2.056097427815e-02f,
    1.165943282015e-03f,
    2.693127651944e-02f,
    7.537786457484e-03f,
    -3.315216826867e-02f,
    -2.160430608211e-02f,
    3.870562548212e-02f,
    4.531863162664e-02f,
    -4.309556042807e-02f,
    -9.455439999237e-02f,
    4.591114125140e-02f,
    3.144025018061e-01f,
    4.531852678637e-01f,
    3.144025018061e-01f,
    4.591114125140e-02f,
    -9.455439999237e-02f,
    -4.309556042807e-02f,
    4.531863162664e-02f,
    3.870562548212e-02f,
    -2.160430608211e-02f,
    -3.315216826867e-02f,
    7.537786457484e-03f,
    2.693127651944e-02f,
    1.165943282015e-03f,
    -2.056097427815e-02f,
    -6.251646323317e-03f,
    1.451898394531e-02f,
    8.711630509180e-03f,
    -9.190856615800e-03f,
    -9.277764217542e-03f,
    4.835481964875e-03f,
    8.566353522024e-03f,
    -1.571614326129e-03f,
    -7.108752780366e-03f,
    -6.147258845630e-04f,
    5.344274990504e-03f,
    1.845560499175e-03f,
    -3.606436804414e-03f,
    -2.315045473339e-03f,
    2.116162822509e-03f,
    2.249565862418e-03f,
    -9.868506884992e-04f,
    -1.870767552596e-03f,
    2.409825173832e-04f,
    1.366947108186e-03f,
    1.651585032757e-04f,
    -8.759140717240e-04f,
    -3.135624269957e-04f,
    4.798851317190e-04f,
    2.982889473219e-04f,
    -2.107020095705e-04f,
    -2.048642509133e-04f,
    6.209579420025e-05f
};

class FirDecimator2 {
public:
    FirDecimator2() { reset(); }

    void reset() {
        for (size_t i = 0; i < NUM_TAPS; ++i) delay_[i] = 0.0f;
        write_index_ = 0;
        phase_ = 0;
    }

    // Procesa una muestra de entrada a 32 kHz.
    // Devuelve true cuando hay una muestra de salida a 16 kHz.
    bool process(float input, float &output) {
        delay_[write_index_] = input;

        // Se genera una salida cada 2 muestras de entrada.
        phase_ ^= 1;
        const bool emit = (phase_ == 0);
        write_index_ = (write_index_ + 1) % NUM_TAPS;

        if (!emit) return false;

        float acc = 0.0f;
        size_t idx = write_index_;
        for (size_t k = 0; k < NUM_TAPS; ++k) {
            idx = (idx == 0) ? (NUM_TAPS - 1) : (idx - 1);
            acc += COEFFS[k] * delay_[idx];
        }
        output = acc;
        return true;
    }

private:
    float delay_[NUM_TAPS];
    size_t write_index_;
    uint8_t phase_;
};
} // namespace PDSAntialias
