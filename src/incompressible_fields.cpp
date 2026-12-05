#include "incompressible_fields.h"
#include "field_interface.h"

#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <mutex>
#include <string>
#include <algorithm>
#include <fftw3.h>
#include <tbb/blocked_range.h>
#include <tbb/global_control.h>
#include <tbb/parallel_for.h>
#include <tbb/task_arena.h>

// NOTE -> Wizard generated

namespace lux{

namespace {

// FFTW's planner state is global. Serialize all non-execution FFTW calls
// made here when independent advection simulations run concurrently.
std::mutex& fftw_planner_mutex() {
    static std::mutex mutex;
    return mutex;
}

struct FFTWFree {
    void operator()(fftw_complex* p) const noexcept {
        std::lock_guard<std::mutex> guard(fftw_planner_mutex());
        fftw_free(p);
    }
};
using ComplexBuffer = std::unique_ptr<fftw_complex, FFTWFree>;

ComplexBuffer make_complex_buffer(std::size_t count) {
    std::lock_guard<std::mutex> guard(fftw_planner_mutex());
    auto* p = fftw_alloc_complex(count);
    if (!p) throw std::bad_alloc();
    return ComplexBuffer(p);
}

template <typename F>
void parallel_cells(std::size_t count, F&& fn) {
    tbb::parallel_for(tbb::blocked_range<std::size_t>(0, count, 4096),
        [&](const tbb::blocked_range<std::size_t>& range) {
            for (std::size_t i = range.begin(); i != range.end(); ++i) fn(i);
        });
}

#ifdef PBVFX_FFTW_THREADS
int fftw_thread_count() {
    const char* text = std::getenv("PHYSVFX_FFT_THREADS");
    if (text && *text) {
        char* end = nullptr;
        const long value = std::strtol(text, &end, 10);
        if (*end || value < 1 || value > 1024)
            throw std::invalid_argument("PHYSVFX_FFT_THREADS must be an integer between 1 and 1024");
        return static_cast<int>(value);
    }
    // Avoid launching very large FFT thread pools for the typical small grid.
    const int arena_threads = tbb::this_task_arena::max_concurrency();
    const auto limit = tbb::global_control::active_value(tbb::global_control::max_allowed_parallelism);
    return std::max(1, std::min({8, arena_threads, static_cast<int>(std::min<std::size_t>(limit, 1024))}));
}
#endif

void transform(fftw_complex* data, int nx, int ny, int nz, int direction) {
    fftw_plan plan;
    {
        std::lock_guard<std::mutex> guard(fftw_planner_mutex());
#ifdef PBVFX_FFTW_THREADS
        static bool initialized = false;
        if (!initialized) {
            if (!fftw_init_threads()) throw std::runtime_error("Could not initialize FFTW threads");
            initialized = true;
        }
        fftw_plan_with_nthreads(fftw_thread_count());
#endif
        plan = fftw_plan_dft_3d(nx, ny, nz, data, data, direction, FFTW_ESTIMATE);
    }
    if (!plan) throw std::runtime_error("Could not create FFTW plan");
    fftw_execute(plan);
    {
        std::lock_guard<std::mutex> guard(fftw_planner_mutex());
        fftw_destroy_plan(plan);
    }
}

int derivative_mode(int index, int size) {
    if (size % 2 == 0 && index == size / 2) return 0;
    return index <= size / 2 ? index : index - size;
}

} // namespace

void project_incompressible(
    std::vector<Vec3>& velocity,
    int nx,
    int ny,
    int nz,
    double lx,
    double ly,
    double lz
) {
    if (nx <= 0 || ny <= 0 || nz <= 0 ||
        !std::isfinite(lx) || !std::isfinite(ly) || !std::isfinite(lz) ||
        lx <= 0.0 || ly <= 0.0 || lz <= 0.0) {
        throw std::invalid_argument("Invalid grid dimensions or box lengths");
    }

    const std::size_t sx = static_cast<std::size_t>(nx);
    const std::size_t sy = static_cast<std::size_t>(ny);
    const std::size_t sz = static_cast<std::size_t>(nz);
    const auto max = std::numeric_limits<std::size_t>::max();

    if (sx > max / sy || sx * sy > max / sz) {
        throw std::overflow_error("Grid size overflows size_t");
    }

    const std::size_t count = sx * sy * sz;

    if (count > max / sizeof(fftw_complex) || velocity.size() != count) {
        throw std::invalid_argument("Velocity array has an invalid size");
    }

    // One complex array per velocity component.
    auto ux = make_complex_buffer(count);
    auto uy = make_complex_buffer(count);
    auto uz = make_complex_buffer(count);

    parallel_cells(count, [&](std::size_t i) {
        ux.get()[i][0] = velocity[i].x;
        ux.get()[i][1] = 0.0;

        uy.get()[i][0] = velocity[i].y;
        uy.get()[i][1] = 0.0;

        uz.get()[i][0] = velocity[i].z;
        uz.get()[i][1] = 0.0;
    });

    transform(ux.get(), nx, ny, nz, FFTW_FORWARD);
    transform(uy.get(), nx, ny, nz, FFTW_FORWARD);
    transform(uz.get(), nx, ny, nz, FFTW_FORWARD);

    constexpr double pi = 3.14159265358979323846;

    parallel_cells(count, [&](std::size_t index) {
        const int i = static_cast<int>(index / (sy * sz));
        const auto rest = index % (sy * sz);
        const int j = static_cast<int>(rest / sz);
        const int k = static_cast<int>(rest % sz);
        const double kx = 2.0 * pi * derivative_mode(i, nx) / lx;
        const double ky = 2.0 * pi * derivative_mode(j, ny) / ly;
        const double kz = 2.0 * pi * derivative_mode(k, nz) / lz;
        const double k_squared = kx * kx + ky * ky + kz * kz;
        if (k_squared == 0.0) return;
        // Apply the same real projection to both complex components.
        for (int part = 0; part < 2; ++part) {
            const double dot = kx * ux.get()[index][part] +
                ky * uy.get()[index][part] + kz * uz.get()[index][part];
            const double factor = dot / k_squared;
            ux.get()[index][part] -= kx * factor;
            uy.get()[index][part] -= ky * factor;
            uz.get()[index][part] -= kz * factor;
        }
    });

    transform(ux.get(), nx, ny, nz, FFTW_BACKWARD);
    transform(uy.get(), nx, ny, nz, FFTW_BACKWARD);
    transform(uz.get(), nx, ny, nz, FFTW_BACKWARD);

    const double normalization = 1.0 / static_cast<double>(count);

    parallel_cells(count, [&](std::size_t i) {
        velocity[i].x = ux.get()[i][0] * normalization;
        velocity[i].y = uy.get()[i][0] * normalization;
        velocity[i].z = uz.get()[i][0] * normalization;
    });
}




namespace {
vspv periodic_velocity(std::shared_ptr<std::vector<Vec3>> samples, const Vector& origin,
                       int nx, int ny, int nz, double voxel_size) {
    const auto index = [ny, nz](int i, int j, int k) -> std::size_t {
        return (static_cast<std::size_t>(i) * static_cast<std::size_t>(ny) + static_cast<std::size_t>(j)) * static_cast<std::size_t>(nz) + static_cast<std::size_t>(k);
    };
    auto eval = [samples, origin, nx, ny, nz, voxel_size, index](const Vector& p) {
        // Wrap before interpolation, including the upper neighbor at each seam.
        auto coord = [](double x, int n, int& lo, int& hi, double& f) {
            double r = std::fmod(x, static_cast<double>(n));
            if (r < 0) r += n;
            // Guard against a rounded r == n.
            if (r >= n) r = 0;
            lo = static_cast<int>(std::floor(r));
            hi = (lo + 1) % n;
            f = r - lo;
        };
        int x0, x1, y0, y1, z0, z1;
        double fx, fy, fz;
        coord((p.x() - origin.x()) / voxel_size, nx, x0, x1, fx);
        coord((p.y() - origin.y()) / voxel_size, ny, y0, y1, fy);
        coord((p.z() - origin.z()) / voxel_size, nz, z0, z1, fz);
        Vector result(0, 0, 0);
        for (int a = 0; a < 2; ++a) for (int b = 0; b < 2; ++b) for (int c = 0; c < 2; ++c) {
            const auto& v = (*samples)[index(a ? x1 : x0, b ? y1 : y0, c ? z1 : z0)];
            const double w = (a ? fx : 1-fx) * (b ? fy : 1-fy) * (c ? fz : 1-fz);
            result += w * Vector(v.x, v.y, v.z);
        }
        return result;
    };
    auto result = funcfield<Vector>(std::move(eval));
    // The grid's reconstructed field uses a centered numerical gradient.
    result->setFDStep(voxel_size);
    return result;
}
}

vspv sample_project_and_wrap(const vspv& field, const Vector& origin,
                             int nx, int ny, int nz, double voxel_size,
                             const vspf& collision, int boundary_iterations,
                             CollisionBoundaryMode boundary_mode) {
    if (!field || nx <= 0 || ny <= 0 || nz <= 0 ||
        !std::isfinite(voxel_size) || voxel_size <= 0 ||
        !std::isfinite(origin.x()) || !std::isfinite(origin.y()) || !std::isfinite(origin.z())) {
        throw std::invalid_argument("Invalid field, origin, dimensions or voxel size");
    }
    if (collision && boundary_iterations <= 0) {
        throw std::invalid_argument("Collision projection iterations must be positive");
    }
    const std::size_t sx = static_cast<std::size_t>(nx);
    const std::size_t sy = static_cast<std::size_t>(ny);
    const std::size_t sz = static_cast<std::size_t>(nz);
    const auto max = std::numeric_limits<std::size_t>::max();
    if (sx > max / sy || sx * sy > max / sz || sx * sy * sz > max / sizeof(Vec3)) {
        throw std::overflow_error("Velocity grid size overflows size_t");
    }
    auto samples = std::make_shared<std::vector<Vec3>>(sx * sy * sz);
    // Cache collision samples and normals; the field is static during a projection.
    std::vector<unsigned char> solid, normal_constraint;
    std::vector<Vec3> normals;
    if (collision) {
        solid.resize(samples->size(), 0);
        if (boundary_mode == CollisionBoundaryMode::FreeSlip) {
            normal_constraint.resize(samples->size(), 0);
            normals.resize(samples->size());
        }
    }
    parallel_cells(samples->size(), [&](std::size_t cell) {
        const int i = static_cast<int>(cell / (sy * sz));
        const std::size_t remainder = cell % (sy * sz);
        const int j = static_cast<int>(remainder / sz);
        const int k = static_cast<int>(remainder % sz);
        const Vector p = origin + Vector(i * voxel_size, j * voxel_size, k * voxel_size);
        const Vector v = field->eval(p);
        (*samples)[cell] = {v.x(), v.y(), v.z()};
        if (collision) {
            const float phi = collision->eval(p);
            if (!std::isfinite(phi)) throw std::invalid_argument("Collision field must be finite");
            solid[cell] = phi < 0.0f;
            if (boundary_mode == CollisionBoundaryMode::FreeSlip) {
                // A centered numerical gradient supports fields without an analytic grad.
                const double e = 0.5 * voxel_size;
                const double px = collision->eval(p + Vector(e,0,0));
                const double mx = collision->eval(p - Vector(e,0,0));
                const double py = collision->eval(p + Vector(0,e,0));
                const double my = collision->eval(p - Vector(0,e,0));
                const double pz = collision->eval(p + Vector(0,0,e));
                const double mz = collision->eval(p - Vector(0,0,e));
                if (!std::isfinite(px) || !std::isfinite(mx) || !std::isfinite(py) ||
                    !std::isfinite(my) || !std::isfinite(pz) || !std::isfinite(mz))
                    throw std::invalid_argument("Collision field must be finite near the grid");
                const Vec3 g{(px-mx)/(2*e), (py-my)/(2*e), (pz-mz)/(2*e)};
                const double mag = std::sqrt(g.x*g.x + g.y*g.y + g.z*g.z);
                if (std::isfinite(mag) && mag > 1e-12 &&
                    (solid[cell] || phi <= voxel_size * mag)) {
                    normals[cell] = {g.x/mag, g.y/mag, g.z/mag};
                    normal_constraint[cell] = 1;
                }
                // A flat/undefined normal deep inside a solid falls back to zero.
            }
        }
    });
    const int iterations = collision ? boundary_iterations : 1;
    for (int iteration = 0; iteration < iterations; ++iteration) {
        project_incompressible(*samples, nx, ny, nz,
                               nx * voxel_size, ny * voxel_size, nz * voxel_size);
        if (collision) {
            parallel_cells(solid.size(), [&](std::size_t cell) {
                if (boundary_mode == CollisionBoundaryMode::NoSlip) {
                    if (solid[cell]) (*samples)[cell] = {0.0, 0.0, 0.0};
                } else if (normal_constraint[cell]) {
                    auto& v = (*samples)[cell];
                    const auto& n = normals[cell];
                    const double vn = v.x*n.x + v.y*n.y + v.z*n.z;
                    v.x -= vn*n.x; v.y -= vn*n.y; v.z -= vn*n.z;
                } else if (solid[cell]) {
                    (*samples)[cell] = {0.0, 0.0, 0.0};
                }
            });
        }
    }

    return periodic_velocity(samples, origin, nx, ny, nz, voxel_size);
}


void save_advection_velocity(const vspv& velocity, const Vector& origin, int nx, int ny,
                             int nz, double voxel_size, const std::string& filename) {
    if (!velocity || nx <= 0 || ny <= 0 || nz <= 0 || !std::isfinite(voxel_size) || voxel_size <= 0)
        throw std::invalid_argument("invalid advection velocity checkpoint settings");
    std::ofstream out(filename, std::ios::binary | std::ios::trunc);
    if (!out) throw std::runtime_error("cannot create advection velocity checkpoint: " + filename);
    const char magic[8] = {'P','V','F','X','V','E','L','1'};
    out.write(magic, sizeof(magic));
    for (int i = 0; i < nx; ++i) for (int j = 0; j < ny; ++j) for (int k = 0; k < nz; ++k) {
        const Vector v = velocity->eval(origin + Vector(i * voxel_size, j * voxel_size, k * voxel_size));
        const double values[3] = {v.x(), v.y(), v.z()};
        out.write(reinterpret_cast<const char*>(values), sizeof(values));
    }
    out.close();
    if (!out) throw std::runtime_error("failed to write advection velocity checkpoint: " + filename);
}

vspv load_advection_velocity(const Vector& origin, int nx, int ny, int nz,
                             double voxel_size, const std::string& filename) {
    if (nx <= 0 || ny <= 0 || nz <= 0 || !std::isfinite(voxel_size) || voxel_size <= 0)
        throw std::invalid_argument("invalid advection velocity checkpoint settings");
    const std::size_t x = static_cast<std::size_t>(nx), y = static_cast<std::size_t>(ny), z = static_cast<std::size_t>(nz);
    const auto max = std::numeric_limits<std::size_t>::max();
    if (x > max / y || x * y > max / z || x * y * z > max / sizeof(Vec3))
        throw std::overflow_error("advection velocity checkpoint is too large");
    std::ifstream in(filename, std::ios::binary);
    char magic[8];
    if (!in.read(magic, sizeof(magic)) || std::string(magic, sizeof(magic)) != "PVFXVEL1")
        throw std::runtime_error("invalid advection velocity checkpoint: " + filename);
    auto values = std::make_shared<std::vector<Vec3>>(x * y * z);
    for (auto& v : *values) {
        double xyz[3];
        if (!in.read(reinterpret_cast<char*>(xyz), sizeof(xyz)) ||
            !std::isfinite(xyz[0]) || !std::isfinite(xyz[1]) || !std::isfinite(xyz[2]))
            throw std::runtime_error("truncated or invalid advection velocity checkpoint: " + filename);
        v = {xyz[0], xyz[1], xyz[2]};
    }
    if (in.peek() != std::char_traits<char>::eof())
        throw std::runtime_error("unexpected data in advection velocity checkpoint: " + filename);
    return periodic_velocity(values, origin, nx, ny, nz, voxel_size);
}

} // end namespace lux
