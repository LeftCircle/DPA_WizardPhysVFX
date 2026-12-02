#include "advection_renders.h"
#include "profile_helpers.h"


namespace lux{


void render_gradient_stretch_cm_with_fft_incompressibility(
    std::string path,
    std::string name
){
    int shadow_voxels_per_side = 50;
    int density_voxels_per_side = 250;
    RenderSettings rs;
    rs.model_halfsize = 1.5;
    rs.cam_dist = 4.5;

    rs.near_dist = 0;//rs.cam_dist - rs.model_halfsize * 2;
    rs.far_dist = 10;//rs.near_dist + rs.model_halfsize * 2.75;
    rs.set_shadow_vs(2.0 * rs.model_halfsize / (float)shadow_voxels_per_side);
    rs.set_density_vs(2.0 * rs.model_halfsize / (float)density_voxels_per_side);
    rs.min_step = 0.025;
    rs.max_step = 8.0 * rs.min_step;
    rs.shadow_step = 0.02;
    rs.shadow_kappa = 5;
    //rs.kappa = 5;
    const float dens_mult = 10.0;
    Camera cam;
    Vector eye = Vector(0, 0, rs.cam_dist);
    Vector view = Vector(0, 0, -1);
    cam.setEyeViewUp(eye, view, Vector(0, 1, 0));
    const auto hw = rs.model_halfsize;

    // The collision field is negative below y = -1, directly under the sphere.
    const vspf collision = isf_plane(Vector(0, -1, 0), Vector(0, 1, 0));
    constexpr int boundary_iterations = 10;
    // Switch to NoSlip to zero all velocity at solid grid samples.
    constexpr auto boundary_mode = CollisionBoundaryMode::FreeSlip;
    auto dens = exclude_collision_from_density(isf_sphere({}, 1.0), collision);
    auto color = make_constant<Color>(Color(1, 1, 1, 0));

    // Now create a velocity field from perlin noise
    const FSVals fsvals(0.5, 3, {}, 3, 2);
    // A periodic FFT box containing [-model_halfsize, model_halfsize).
    // Keep this much coarser than the render density resolution initially.
    constexpr int velocity_resolution = 64;
    const double velocity_voxel_size = 2.0 * hw / velocity_resolution;
    const Vector velocity_origin(-hw, -hw, -hw);
    // vspv noise_field = funcfield<Vector>([fsvals](const Vector& p) {
    //     return 4.0 * fspn<Vector, Vector>(fsvals, p) + Vector(0, -5, 0);
    // });
    vspv noise_field = funcfield<Vector>([fsvals](const Vector& p) {
        const double radius = 0.7;
        const double height = 0.8;

        const double weight = std::exp(
            -(p.x() * p.x() + p.z() * p.z()) / (2.0 * radius * radius)
            - p.y() * p.y() / (2.0 * height * height));

        const Vector downward(0, -2.0 * weight, 0);
        return 0.3 * fspn<Vector, Vector>(fsvals, p) + downward;
    });
    vspv incompressible_vel = sample_project_and_wrap(
        noise_field, velocity_origin, velocity_resolution, velocity_resolution,
        velocity_resolution, velocity_voxel_size, collision, boundary_iterations, boundary_mode);

    // Now we are going to render our frames.
    // We want to advect the sphere each step
    int n_frames = 48;
    const float dt = 0.5;
    const int n_steps = 3;
    for (int frame = 0; frame < n_frames; frame++){
        // start by creating the CM
       
        // Now create shadow maps and render
        PointLight key(Color(1.0, 0.001, 0.001, 0), rotation(Vector(0, 1.5 * hw, 1.5 * hw), Vector(0, 1, 0), 0), rs.shadow_kappa);
        PointLight fill(Color(0.001, 1.0, 0.001, 0), rotation(Vector(0, -1.5 * hw, 0), Vector(0, 1, 0), 0), rs.shadow_kappa * 0.4);
        PointLight rim(Color(0.001, 0.001, 1.0, 0), rotation(Vector(0, 0, -1.5 * hw), Vector(0, 1, 0), 0), rs.shadow_kappa * 0.1);
        std::vector<PointLight> lights = {key, fill, rim};
        auto key_grid = time_func("dsm", make_dsm_grid, dens, rs.get_shadow_vs(), rs.get_shadow_bounds(), lights[0], rs.shadow_step, lights[0].kappa);
        auto fill_grid = make_dsm_grid(dens, rs.get_shadow_vs(), rs.get_shadow_bounds(), lights[1], rs.shadow_step, lights[1].kappa);
        auto rim_grid = make_dsm_grid(dens, rs.get_shadow_vs(), rs.get_shadow_bounds(), lights[2], rs.shadow_step, lights[2].kappa);
        std::vector<GridPtr<float>> dsms = {key_grid, fill_grid, rim_grid};
    
        auto filename = path + name + "." + StringFuncs::get_zero_padded_number_string(frame, 4) + ".exr";
        time_func("render", cpu_render_frame_unoptimized, rs, dens, color, dsms, lights, cam, filename, "");
        
        // Both density and velocity use the same previous velocity and map.
        if (frame + 1 == n_frames) break;
        auto cm = gradient_stretch(incompressible_vel, dt, n_steps);
        auto cm_grid = stamp_map_to_grid(cm, rs.get_density_bounds(), rs.get_density_vs());
        auto gridded_cm = make_grid_field_map(cm_grid);
        dens = exclude_collision_from_density(advect_cm(dens, gridded_cm), collision);
        incompressible_vel = make_warp_field<Vector>(incompressible_vel, gridded_cm);
        incompressible_vel = sample_project_and_wrap(
            incompressible_vel, velocity_origin, velocity_resolution, velocity_resolution,
            velocity_resolution, velocity_voxel_size, collision, boundary_iterations, boundary_mode);

    }

}




}// end namespace lux