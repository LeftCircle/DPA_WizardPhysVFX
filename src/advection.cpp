#include "advection.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace lux {
namespace {

// The slides use row vectors and the Pauli matrices defined by LinearAlgebra.
Matrix rotor_matrix(const Vector& alpha) {
    const double angle = alpha.magnitude();
    if (angle < 1e-12) return unitMatrix();
    return rotation(alpha / angle, angle);
}

Vector vorticity(const vspv& velocity, const Vector& p) {
    const Matrix g = velocity->grad(p); // g(i,j) = d velocity_i / d x_j
    return Vector(g(2,1) - g(1,2), g(0,2) - g(2,0), g(1,0) - g(0,1));
}

struct IGSResult {
    Vector position;
    Matrix rotor;
};

IGSResult integrate_igs(const vspv& velocity, const Vector& p, double dt, int steps) {
    Vector x = p;
    Vector alpha(0, 0, 0);
    const Vector u = velocity->eval(p);
    for (int i = 0; i < steps; ++i) {
        // Both updates use the previous position and rotor (slides 7, eqs. 7-8).
        const Vector omega = vorticity(velocity, x);
        x = x - dt * (u * rotor_matrix(alpha));
        alpha = alpha - (0.5 * dt) * omega;
    }
    return {x, rotor_matrix(alpha)};
}

} // namespace

vspf advect_cm(const vspf& dens, const vspv& cm) {
    return make_warp_field(dens, cm);
}

vspf exclude_collision_from_density(const vspf& dens, const vspf& collision) {
    if (!dens || !collision) throw std::invalid_argument("Density and collision fields are required");
    return funcfield<float>([dens, collision](const Vector& p) {
        return std::max(dens->eval(p), -collision->eval(p));
    });
}

vspv gradient_stretch(const vspv& velocity_field, float timestep, int n_steps) {
    if (!velocity_field || !std::isfinite(timestep) || n_steps <= 0) {
        throw std::invalid_argument("IGS needs a velocity field, finite timestep and positive step count");
    }
    const double dt = static_cast<double>(timestep) / n_steps;
    auto eval = [velocity_field, dt, n_steps](const Vector& p) {
        return integrate_igs(velocity_field, p, dt, n_steps).position;
    };
    auto grad = [velocity_field, dt, n_steps](const Vector& p) {
        // Per the slides this is the rotation-only approximation, not generally
        // the exact derivative of eval: incompressible flow can also strain.
        return integrate_igs(velocity_field, p, dt, n_steps).rotor;
    };
    return funcfield<Vector>(std::move(eval), std::move(grad));
}

} // namespace lux
