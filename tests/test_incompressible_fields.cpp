#include <catch2/catch_test_macros.hpp>
#include <catch2/catch_approx.hpp>

#include <cmath>
#include <cstddef>
#include <vector>
#include <tbb/global_control.h>

#include "field_interface.h"
#include "openvdb_helpers.h"
#include "incompressible_fields.h"


using namespace lux;



// TEST_CASE("test fftw"){
//     // create 2 pi periodic box with u(x, y, z) = (sinx, sinx, 0)
//     // divergence is cosx, after projection should be
//     // u(x, y, z) = (0, sinx, 0)
//     const float vs = 0.25;
//     auto grid = create_grid<Vector>(vs);
//     auto stamp_func = [](const Vector& pos){
//         return Vector(sin(pos.x()), sin(pos.x()), 0);
//     };
//     auto proj_result_func = [](const Vector& pos){
//         return Vector(0, sin(pos.x()), 0);
//     };
//     const Vector llc(-2, -2, -2);
//     const Vector urc(2, 2, 2);
//     auto bounds = world_space_to_bounds(llc, urc, vs);
//     stamp_grid<Vector>(grid, stamp_func, [](const Vector& p){return true;}, bounds);

// }


using namespace lux;

TEST_CASE("FFTW projects a periodic velocity field") {
    openvdb::initialize();

    constexpr int N = 32;
    constexpr double pi = 3.14159265358979323846;

    // create_grid takes a float voxel size. Use the actual float value
    // to compute the FFT box length.
    const float vs = static_cast<float>(2.0 * pi / N);
    const double box_length = N * static_cast<double>(vs);
    const double wave_number = 2.0 * pi / box_length;

    auto input_grid = create_grid<Vector>(vs);
    auto projected_grid = create_grid<Vector>(vs);

    // N samples per axis, without duplicating the periodic endpoint.
    const openvdb::CoordBBox bounds(
        openvdb::Coord(0, 0, 0),
        openvdb::Coord(N - 1, N - 1, N - 1)
    );

    auto input_field = [wave_number](const Vector& pos) {
        const double s = std::sin(wave_number * pos.x());
        return Vector(s, s, 0.0);
    };

    stamp_grid<Vector>(
        input_grid,
        input_field,
        [](const Vector&) { return true; },
        bounds
    );

    // project_incompressible uses:
    // index = ((i * ny) + j) * nz + k
    const auto index = [](int i, int j, int k) -> std::size_t {
        return (static_cast<std::size_t>(i) * N + j) * N + k;
    };

    std::vector<lux::Vec3> velocity(
        static_cast<std::size_t>(N) * N * N
    );

    // Copy the OpenVDB values into the dense FFT input.
    auto input_accessor = input_grid->getConstAccessor();

    for (int i = 0; i < N; ++i) {
        for (int j = 0; j < N; ++j) {
            for (int k = 0; k < N; ++k) {
                const auto value = input_accessor.getValue(
                    openvdb::Coord(i, j, k)
                );

                velocity[index(i, j, k)] = {
                    static_cast<double>(value.x()),
                    static_cast<double>(value.y()),
                    static_cast<double>(value.z())
                };
            }
        }
    }

    // This modifies the dense vector in place.
    project_incompressible(
        velocity,
        N, N, N,
        box_length, box_length, box_length
    );

    // Copy the projected values into a separate OpenVDB grid.
    auto output_accessor = projected_grid->getAccessor();

    for (int i = 0; i < N; ++i) {
        for (int j = 0; j < N; ++j) {
            for (int k = 0; k < N; ++k) {
                const auto& value = velocity[index(i, j, k)];

                output_accessor.setValue(
                    openvdb::Coord(i, j, k),
                    openvdb::Vec3s(
                        static_cast<float>(value.x),
                        static_cast<float>(value.y),
                        static_cast<float>(value.z)
                    )
                );
            }
        }
    }

    // Check the projected grid at every sampled coordinate.
    auto projected_accessor = projected_grid->getConstAccessor();

    for (int i = 0; i < N; ++i) {
        const double expected_y =
            std::sin(2.0 * pi * static_cast<double>(i) / N);

        for (int j = 0; j < N; ++j) {
            for (int k = 0; k < N; ++k) {
                const auto value = projected_accessor.getValue(
                    openvdb::Coord(i, j, k)
                );

                REQUIRE(value.x() == Catch::Approx(0.0).margin(1e-5));
                REQUIRE(value.y() == Catch::Approx(expected_y).margin(1e-5));
                REQUIRE(value.z() == Catch::Approx(0.0).margin(1e-5));
            }
        }
    }
}

TEST_CASE("parallel projection agrees with single-threaded projection and collision") {
    constexpr int n = 24;
    constexpr double h = 0.25;
    const Vector origin(-3, -3, -3);
    const auto velocity = funcfield<Vector>([](const Vector& p) {
        return Vector(std::sin(p.x()) + 0.2 * p.y(),
                      std::cos(p.z()) - 1.0, std::sin(p.y()));
    });
    const auto floor = funcfield<float>([](const Vector& p) {
        return static_cast<float>(p.y() + 0.5);
    });
    for (const auto mode : {CollisionBoundaryMode::NoSlip, CollisionBoundaryMode::FreeSlip}) {
        vspv serial, parallel;
        {
            tbb::global_control single(tbb::global_control::max_allowed_parallelism, 1);
            serial = sample_project_and_wrap(velocity, origin, n, n, n, h, floor, 3, mode);
        }
        {
            tbb::global_control multi(tbb::global_control::max_allowed_parallelism, 4);
            parallel = sample_project_and_wrap(velocity, origin, n, n, n, h, floor, 3, mode);
        }
        for (int i = 0; i < n; ++i) for (int j = 0; j < n; ++j) for (int k = 0; k < n; ++k) {
            const Vector p = origin + Vector(i*h, j*h, k*h);
            const Vector a = serial->eval(p), b = parallel->eval(p);
            REQUIRE(a.x() == Catch::Approx(b.x()).margin(1e-9));
            REQUIRE(a.y() == Catch::Approx(b.y()).margin(1e-9));
            REQUIRE(a.z() == Catch::Approx(b.z()).margin(1e-9));
        }
    }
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
