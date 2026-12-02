#pragma once

#include "field_interface.h"
#include "openvdb_helpers.h"

namespace lux{


// template <typename AdvectFunc>
// vspv log_advection_gridded(const vspv& velocity_field, float dt, int n_steps, AdvectFunc adv){
//     float dt = dt / pow(2, n_steps);
//     auto X = adv(make_identity_field(), velocity_field, dt);
//     // optional gridding of the CM at each step
//     X = make_grid_field_map()
// }

// Advection through a characteristic map
vspf advect_cm(const vspf& dens, const vspv& cm, float dt);
vspv gradient_stretch(const vspv& velocity_field, float timestep, int n_steps);



} // end namespace lux