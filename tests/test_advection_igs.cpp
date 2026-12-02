#include <catch2/catch_test_macros.hpp>
#include <catch2/catch_approx.hpp>

#include <cmath>
#include "advection.h"
#include "incompressible_fields.h"

using namespace lux;
using Catch::Approx;

TEST_CASE("IGS maps zero and constant velocity correctly") {
    const Vector p(1.0, -2.0, 3.0);
    auto zero = funcfield<Vector>([](const Vector&) { return Vector(0, 0, 0); });
    auto identity = gradient_stretch(zero, 0.7f, 4);
    const Vector q = identity->eval(p);
    REQUIRE(q.x() == Approx(p.x()));
    REQUIRE(q.y() == Approx(p.y()));
    REQUIRE(q.z() == Approx(p.z()));
    const Matrix r = identity->grad(p);
    REQUIRE(r(0,0) == Approx(1));
    REQUIRE(r(1,1) == Approx(1));
    REQUIRE(r(2,2) == Approx(1));
    auto u = funcfield<Vector>([](const Vector&) { return Vector(1, 2, -3); });
    auto map = gradient_stretch(u, 0.5f, 3);
    const Vector moved = map->eval(p);
    REQUIRE(moved.x() == Approx(0.5));
    REQUIRE(moved.y() == Approx(-3.0));
    REQUIRE(moved.z() == Approx(4.5));
    REQUIRE_THROWS(gradient_stretch(u, 1.0f, 0));
}

TEST_CASE("IGS uses the slide rotor and backward rotation") {
    auto rotation_field = funcfield<Vector>([](const Vector& p) {
        return Vector(-p.y(), p.x(), 0);
    });
    const Vector p(1, 0, 0);
    auto cm = gradient_stretch(rotation_field, 0.2f, 100);
    const Vector back = cm->eval(p);
    REQUIRE(back.x() == Approx(std::cos(0.2)).margin(0.001));
    REQUIRE(back.y() == Approx(-std::sin(0.2)).margin(0.001));
    const Matrix rotor = cm->grad(p);
    REQUIRE(rotor(0,0) == Approx(std::cos(0.2)).margin(1e-6));
    REQUIRE(rotor(0,1) == Approx(-std::sin(0.2)).margin(1e-6));
    REQUIRE(rotor(1,0) == Approx(std::sin(0.2)).margin(1e-6));
}

TEST_CASE("FFT projection wrapper retains transverse noise and wraps") {
    constexpr int n = 16;
    constexpr double pi = 3.14159265358979323846;
    const double h = 2 * pi / n;
    const Vector origin(-1.0, -2.0, -3.0);
    auto input = funcfield<Vector>([origin](const Vector& p) {
        const double s = std::sin(p.x() - origin.x());
        return Vector(s, s, 0);
    });
    auto projected = sample_project_and_wrap(input, origin, n, n, n, h);
    const Vector at = origin + Vector(3 * h, 5 * h, 7 * h);
    const Vector v = projected->eval(at);
    REQUIRE(v.x() == Approx(0).margin(1e-10));
    REQUIRE(v.y() == Approx(std::sin(3 * h)).margin(1e-10));
    REQUIRE(v.z() == Approx(0).margin(1e-10));
    const Vector across = projected->eval(at + Vector(2 * pi, -2 * pi, 2 * pi));
    REQUIRE(across.y() == Approx(v.y()).margin(1e-10));
    const Vector seam = projected->eval(origin + Vector(-0.5 * h, 0, 0));
    REQUIRE(seam.y() == Approx(-0.5 * std::sin(h)).margin(1e-10));
    REQUIRE_THROWS(sample_project_and_wrap(input, origin, 0, n, n, h));
}

TEST_CASE("Collision projection masks an arbitrary negative-inside field") {
    constexpr int n = 16;
    constexpr double h = 0.25;
    const Vector origin(-2, -2, -2);
    auto input = funcfield<Vector>([](const Vector&) { return Vector(1.0, -1.0, 0.5); });
    auto solid = funcfield<float>([](const Vector& p) {
        return static_cast<float>(p.magnitude() - 0.6);
    });
    auto result = sample_project_and_wrap(input, origin, n, n, n, h, solid, 10);
    const Vector center = result->eval(Vector(0, 0, 0));
    REQUIRE(center.x() == Approx(0).margin(1e-12));
    REQUIRE(center.y() == Approx(0).margin(1e-12));
    REQUIRE(center.z() == Approx(0).margin(1e-12));
    // The obstacle should not simply zero the whole grid.
    REQUIRE(result->eval(Vector(1.5, 0, 0)).magnitude() > 0.01);
    REQUIRE_THROWS(sample_project_and_wrap(input, origin, n, n, n, h, solid, 0));
}

TEST_CASE("Repeated floor projection reduces sampled divergence") {
    constexpr int n = 16;
    constexpr double h = 0.25;
    constexpr double pi = 3.14159265358979323846;
    const Vector origin(-2, -2, -2);
    auto input = funcfield<Vector>([](const Vector& p) {
        return Vector(0.5, -0.6 + 0.25 * std::sin(2 * pi * p.x() / (n * h)), 0);
    });
    auto floor = funcfield<float>([](const Vector& p) { return static_cast<float>(p.y() + 1.0); });
    auto once = sample_project_and_wrap(input, origin, n, n, n, h, floor, 1);
    auto repeated = sample_project_and_wrap(input, origin, n, n, n, h, floor, 20);
    auto divergence_rms = [&](const vspv& v) {
        double sum = 0;
        for (int i = 0; i < n; ++i) for (int j = 0; j < n; ++j) for (int k = 0; k < n; ++k) {
            const Vector p = origin + Vector(i*h, j*h, k*h);
            const double d = ((v->eval(p + Vector(h,0,0)).x() - v->eval(p - Vector(h,0,0)).x()) +
                              (v->eval(p + Vector(0,h,0)).y() - v->eval(p - Vector(0,h,0)).y()) +
                              (v->eval(p + Vector(0,0,h)).z() - v->eval(p - Vector(0,0,h)).z())) / (2*h);
            sum += d*d;
        }
        return std::sqrt(sum / (n*n*n));
    };
    REQUIRE(divergence_rms(repeated) < divergence_rms(once));
    REQUIRE(repeated->eval(Vector(0, -1.5, 0)).magnitude() == Approx(0).margin(1e-12));
}

TEST_CASE("Density is excluded from a negative-inside collider") {
    auto density = funcfield<float>([](const Vector& p) { return static_cast<float>(p.magnitude() - 1.5); });
    auto collision = funcfield<float>([](const Vector& p) { return static_cast<float>(p.magnitude() - 0.5); });
    auto clipped = exclude_collision_from_density(density, collision);
    REQUIRE(clipped->eval(Vector(0, 0, 0)) > 0);
    REQUIRE(clipped->eval(Vector(1, 0, 0)) < 0);
    REQUIRE(clipped->eval(Vector(2, 0, 0)) > 0);
    REQUIRE_THROWS(exclude_collision_from_density({}, collision));
}

TEST_CASE("Free slip preserves tangent velocity at a planar collision") {
    constexpr int n = 16;
    constexpr double h = 0.25;
    const Vector origin(-2, -2, -2);
    auto flow = funcfield<Vector>([](const Vector&) { return Vector(1, -1, 0.5); });
    auto floor = funcfield<float>([](const Vector& p) { return static_cast<float>(p.y() + 1.0); });
    auto slip = sample_project_and_wrap(flow, origin, n, n, n, h, floor, 5,
                                        CollisionBoundaryMode::FreeSlip);
    auto no_slip = sample_project_and_wrap(flow, origin, n, n, n, h, floor, 5,
                                           CollisionBoundaryMode::NoSlip);
    // On the wall and inside the solid, normal flow is removed, but tangent survives.
    for (double y : {-1.5, -1.0, -0.875}) {
        const Vector v = slip->eval(Vector(0, y, 0));
        REQUIRE(v.x() == Approx(1).margin(1e-10));
        REQUIRE(v.y() == Approx(0).margin(1e-10));
        REQUIRE(v.z() == Approx(0.5).margin(1e-10));
    }
    REQUIRE(no_slip->eval(Vector(0, -1.5, 0)).magnitude() == Approx(0).margin(1e-10));
}

TEST_CASE("Free slip uses collision normals for a curved obstacle") {
    constexpr int n = 16;
    constexpr double h = 0.25;
    const Vector origin(-2, -2, -2);
    auto flow = funcfield<Vector>([](const Vector&) { return Vector(1, 2, 0); });
    auto sphere = funcfield<float>([](const Vector& p) {
        return static_cast<float>(p.magnitude() - 0.5);
    });
    // One iteration isolates the local boundary projection.
    auto slip = sample_project_and_wrap(flow, origin, n, n, n, h, sphere, 1,
                                        CollisionBoundaryMode::FreeSlip);
    const Vector surface = slip->eval(Vector(0.5, 0, 0));
    REQUIRE(surface.x() == Approx(0).margin(1e-8));
    REQUIRE(surface.y() == Approx(2).margin(1e-8));
    // At the center the normal is undefined; the safe fallback is zero.
    REQUIRE(slip->eval(Vector(0,0,0)).magnitude() == Approx(0).margin(1e-10));
}
