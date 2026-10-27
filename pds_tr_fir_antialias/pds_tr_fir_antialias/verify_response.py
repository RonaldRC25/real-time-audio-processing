import numpy as np
import matplotlib.pyplot as plt
from scipy.signal import freqz

FS_IN = 32000
FS_OUT = 16000
F_PASS = 6500
F_STOP = 8000
ATT_DB = 60
h = np.loadtxt("fir_coefficients.csv", delimiter=",", skiprows=1, usecols=1)

f, H = freqz(h, worN=131072, fs=FS_IN)
mag_db = 20 * np.log10(np.maximum(np.abs(H), 1e-12))
passband = f <= F_PASS
stopband = f >= F_STOP

print(f"Passband min/max: {mag_db[passband].min():.4f} / {mag_db[passband].max():.4f} dB")
print(f"Stopband maximum: {mag_db[stopband].max():.4f} dB")
print(f"Group delay: {(len(h)-1)/2/FS_IN*1000:.4f} ms")

plt.figure(figsize=(10,5))
plt.plot(f, mag_db)
plt.axvline(F_PASS, linestyle="--", label="Passband edge 6.5 kHz")
plt.axvline(F_STOP, linestyle="--", label="Stopband edge 8 kHz")
plt.axhline(-ATT_DB, linestyle=":", label="-60 dB")
plt.xlim(0, FS_IN/2)
plt.ylim(-100,5)
plt.xlabel("Frequency (Hz)")
plt.ylabel("Magnitude (dB)")
plt.title("PDS-TR FIR antialias response")
plt.grid(True)
plt.legend()
plt.tight_layout()
plt.show()
