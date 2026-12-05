#pragma once

/*
NOTE - FFTW implementation is wizard generated
*/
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
