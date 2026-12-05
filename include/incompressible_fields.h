#pragma once

/*
NOTE - FFTW implementation is wizard generated
*/
#include <fftw3.h>

#include "volume.h"

#include <cmath>
#include <cstddef>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>


namespace lux{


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
);


// NoSlip preserves the existing solid-zero constraint. FreeSlip removes the
// normal component inside the solid and in a one-voxel fluid-side band.
// Both are grid approximations, rather than exact interface conditions.
enum class CollisionBoundaryMode { NoSlip, FreeSlip };

// Sample field at origin + (i,j,k)*voxel_size, project in a periodic box,
// and return a periodically trilinear-interpolated velocity field. The box
// lengths are nx/ny/nz times voxel_size; the endpoint is not duplicated.
// The final operation applies the collision constraint at the grid samples.
vspv sample_project_and_wrap(const vspv& field, const Vector& origin,
                             int nx, int ny, int nz, double voxel_size,
                             const vspf& collision = {}, int boundary_iterations = 10,
                             CollisionBoundaryMode boundary_mode = CollisionBoundaryMode::NoSlip);

// Store and restore a projected periodic velocity on its original grid.
void save_advection_velocity(const vspv& velocity, const Vector& origin, int nx, int ny,
                             int nz, double voxel_size, const std::string& filename);
vspv load_advection_velocity(const Vector& origin, int nx, int ny, int nz,
                             double voxel_size, const std::string& filename);

} // end namespace lux
