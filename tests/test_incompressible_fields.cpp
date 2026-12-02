#include <catch2/catch_test_macros.hpp>
#include <catch2/catch_approx.hpp>
#include "field_interface.h"
#include "openvdb_helpers.h"

#include <fftw3.h>

using namespace lux;



TEST_CASE("test fftw"){
    // create 2 pi periodic box with u(x, y, z) = (sinx, sinx, 0)
    // divergence is cosx, after projection should be
    // u(x, y, z) = (0, sinx, 0)
    const float vs = 0.25;
    auto grid = create_grid<Vector>(vs);
    auto stamp_func = [](const Vector& pos){
        return Vector(sin(pos.x()), sin(pos.x()), 0);
    };
    auto proj_result_func = [](const Vector& pos){
        return Vector(0, sin(pos.x()), 0);
    };
    const Vector llc(-2, -2, -2);
    const Vector urc(2, 2, 2);
    auto bounds = world_space_to_bounds(llc, urc, vs);
    stamp_grid<Vector>(grid, stamp_func, [](const Vector& p){return true;}, bounds);
    
}


TEST_CASE("Test FFT incompressible field"){
    // Create a velocity field with noise
    auto fspn = make_fspn(FSVals(0.5, 3, {}, 3, 2));
    auto gridded_noise = create_float_grid(0.25);
    //stamp_


    // confirm that the velocity field is not incompressible (jacobian is not 1)

    // run FFT on it to make incompressible

    // confirm jocabian is ~1

}