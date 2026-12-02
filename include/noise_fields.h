#pragma once

#include <cassert>
#include <algorithm>
#include <utility>

#include "perlin.h"
#include "volume.h"
#include "fractal_sum_noise.h"
#include "db_perlin.h"
#include "field_operations.h"
#include "helper_functions.h"
#include <type_traits>

namespace lux{


template<typename T = float, typename Vec>
T fspn(const FSVals& vals, const Vec& v) {
    static_assert(
        std::is_same_v<T, float> ||
        std::is_same_v<T, double> ||
        std::is_same_v<T, Vector>,
        "fspn supports float, double, or lux::Vector output"
    );

    return fractal_sum<T, Vec>(
        v,
        [](const Vec& p) -> T {
            // Could be generalized to take arbitrary 3D data type
            if constexpr (std::is_same_v<T, Vector>) {
                const float x = static_cast<float>(p.x());
                const float y = static_cast<float>(p.y());
                const float z = static_cast<float>(p.z());
                
                // fixed random offsets to keep smooth noise in 3D space
                return Vector(
                    db::perlin<float>(x, y, z),
                    db::perlin<float>(x + 17.31f, y + 43.17f, z + 7.91f),
                    db::perlin<float>(x + 61.73f, y + 13.57f, z + 29.37f)
                );
            } else {
                return db::perlin<T>(
                    static_cast<T>(p.x()),
                    static_cast<T>(p.y()),
                    static_cast<T>(p.z())
                );
            }
        },
        vals
    );
}


vspf make_fspn(
    float r, // roughness
    float octaves,
    const Vector& translation,
    float freq,
    float fjump
);

vspf make_fspn(const FSVals&& vals);

vspf make_fade_factor(
    const Vector& center,
    float fade,
    float radius
);


}



