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
