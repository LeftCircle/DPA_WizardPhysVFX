#pragma once

#include "advection.h"
#include "field_interface.h"
#include "openvdb_helpers.h"
#include "incompressible_fields.h"
#include "level_set_render_cuda.h"

namespace lux{


void render_gradient_stretch_cm_with_fft_incompressibility(
    std::string path,
    std::string name
);



}// end namespace lux