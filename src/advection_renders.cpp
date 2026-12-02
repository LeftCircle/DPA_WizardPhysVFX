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
    rs.min_step = 0.0001;
    rs.max_step = 8.0 * rs.min_step;
    rs.shadow_step = 0.0002;
    rs.shadow_kappa = 5;
    //rs.kappa = 5;
    const float dens_mult = 10.0;
    Camera cam;
    Vector eye = Vector(0, 0, rs.cam_dist);
    Vector view = Vector(0, 0, -1);
    cam.setEyeViewUp(eye, view, Vector(0, 1, 0));
    const auto hw = rs.model_halfsize;

    // let's start with a basic sphere
    auto dens = isf_sphere({}, 1.0);
    auto color = make_constant<Color>(Color(1, 1, 1, 0));

    // Now create a velocity field from perlin noise
    const FSVals fsvals(0.5, 3, {}, 3, 2);
    const Vector noise_pos(0.1, 0.1, 0.1);
    // we have to stamp velocity noise to a grid
    auto noise_grid = create_grid<Vector>(rs.get_density_vs());
    auto stamp_func = [&fsvals](const Vector& p){
        return fspn<Vector, Vector>(fsvals, p);
    };
    stamp_grid<Vector>(noise_grid, stamp_func, [](const Vector& v){return true;}, rs.get_density_bounds());

    // now make it incompressible with fftw
    auto incompressible_vel = nullptr; // not sure how to do this yet

    // Now we are going to render our frames.
    // We want to advect the sphere each step
    int n_frames = 10;
    const float dt = 0.1;
    const float n_steps = 3;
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
        time_func("render", cpu_render_frame_unoptimized, rs, dens, color, dsms, lights, cam, filename);
        // Now update the cm/velocity field
        auto cm = gradient_stretch(incompressible_vel, dt, 3);
        dens = advect_cm(dens, cm);
        incompressible_vel = make_warp_field<Vector>(incompressible_vel, cm);
        incompressible_vel = sample_project_and_wrap(incompressible_vel);

    }

}




}// end namespace lux