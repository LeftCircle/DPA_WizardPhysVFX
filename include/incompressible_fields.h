#pragma once

namespace lux{

// These are wizard generated functions
#include <fftw3.h>

#include <cmath>
#include <cstddef>
#include <limits>
#include <memory>
#include <stdexcept>
#include <vector>

struct Vec3 {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
};

namespace {

// fftw_complex is a pair of doubles. FFTW owns its allocation.
struct FFTWFree {
    void operator()(fftw_complex* p) const noexcept {
        fftw_free(p);
    }
};

using ComplexBuffer = std::unique_ptr<fftw_complex, FFTWFree>;

ComplexBuffer make_complex_buffer(std::size_t count) {
    auto* p = fftw_alloc_complex(count);
    if (!p) {
        throw std::bad_alloc();
    }
    return ComplexBuffer(p);
}

// Run an in-place complex 3D transform.
void transform(
    fftw_complex* data,
    int nx,
    int ny,
    int nz,
    int direction
) {
    fftw_plan plan = fftw_plan_dft_3d(
        nx, ny, nz,
        data, data,
        direction,
        FFTW_ESTIMATE
    );

    if (!plan) {
        throw std::runtime_error("Could not create FFTW plan");
    }

    fftw_execute(plan);
    fftw_destroy_plan(plan);
}

// Return the signed mode number for a real-valued spectral derivative.
//
// For an even-sized dimension, its Nyquist derivative is set to zero.
// This convention preserves the Hermitian symmetry required for a
// real-valued inverse transform.
int derivative_mode(int index, int size) {
    if (size % 2 == 0 && index == size / 2) {
        return 0;
    }

    return index <= size / 2 ? index : index - size;
}

} // namespace


// Mutates velocity in place. Layout: ((i * ny) + j) * nz + k.
void project_incompressible(
    std::vector<Vec3>& velocity,
    int nx,
    int ny,
    int nz,
    double lx,
    double ly,
    double lz
) {
    if (nx <= 0 || ny <= 0 || nz <= 0 ||
        !std::isfinite(lx) || !std::isfinite(ly) || !std::isfinite(lz) ||
        lx <= 0.0 || ly <= 0.0 || lz <= 0.0) {
        throw std::invalid_argument("Invalid grid dimensions or box lengths");
    }

    const std::size_t sx = static_cast<std::size_t>(nx);
    const std::size_t sy = static_cast<std::size_t>(ny);
    const std::size_t sz = static_cast<std::size_t>(nz);
    const auto max = std::numeric_limits<std::size_t>::max();

    if (sx > max / sy || sx * sy > max / sz) {
        throw std::overflow_error("Grid size overflows size_t");
    }

    const std::size_t count = sx * sy * sz;

    if (count > max / sizeof(fftw_complex) || velocity.size() != count) {
        throw std::invalid_argument("Velocity array has an invalid size");
    }

    // One complex array per velocity component.
    auto ux = make_complex_buffer(count);
    auto uy = make_complex_buffer(count);
    auto uz = make_complex_buffer(count);

    for (std::size_t i = 0; i < count; ++i) {
        ux.get()[i][0] = velocity[i].x;
        ux.get()[i][1] = 0.0;

        uy.get()[i][0] = velocity[i].y;
        uy.get()[i][1] = 0.0;

        uz.get()[i][0] = velocity[i].z;
        uz.get()[i][1] = 0.0;
    }

    transform(ux.get(), nx, ny, nz, FFTW_FORWARD);
    transform(uy.get(), nx, ny, nz, FFTW_FORWARD);
    transform(uz.get(), nx, ny, nz, FFTW_FORWARD);

    constexpr double pi = 3.14159265358979323846;

    for (int i = 0; i < nx; ++i) {
        const double kx = 2.0 * pi * derivative_mode(i, nx) / lx;

        for (int j = 0; j < ny; ++j) {
            const double ky = 2.0 * pi * derivative_mode(j, ny) / ly;

            for (int k = 0; k < nz; ++k) {
                const double kz = 2.0 * pi * derivative_mode(k, nz) / lz;

                const double k_squared = kx * kx + ky * ky + kz * kz;
                if (k_squared == 0.0) {
                    continue;
                }

                const std::size_t index =
                    (static_cast<std::size_t>(i) * sy +
                     static_cast<std::size_t>(j)) * sz +
                    static_cast<std::size_t>(k);

                // Apply the same real projection to both the real and
                // imaginary parts of the complex velocity coefficients.
                for (int part = 0; part < 2; ++part) {
                    const double dot =
                        kx * ux.get()[index][part] +
                        ky * uy.get()[index][part] +
                        kz * uz.get()[index][part];

                    const double factor = dot / k_squared;

                    ux.get()[index][part] -= kx * factor;
                    uy.get()[index][part] -= ky * factor;
                    uz.get()[index][part] -= kz * factor;
                }
            }
        }
    }

    transform(ux.get(), nx, ny, nz, FFTW_BACKWARD);
    transform(uy.get(), nx, ny, nz, FFTW_BACKWARD);
    transform(uz.get(), nx, ny, nz, FFTW_BACKWARD);

    const double normalization = 1.0 / static_cast<double>(count);

    for (std::size_t i = 0; i < count; ++i) {
        velocity[i].x = ux.get()[i][0] * normalization;
        velocity[i].y = uy.get()[i][0] * normalization;
        velocity[i].z = uz.get()[i][0] * normalization;
    }
}




} // end namespace lux