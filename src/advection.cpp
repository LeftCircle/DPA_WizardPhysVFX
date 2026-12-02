#include "advection.h"



namespace lux{


vspf advect_cm(const vspf& dens, const vspv& cm){
    auto gx = make_warp_field(dens, cm);
    return gx;
}

vspv gradient_stretch(const vspv& velocity_field, float timestep, int n_steps){
    //float dt = dt / pow(2, n_steps);
    const double dt = timestep/(n_steps+1);
    auto eval = [velocity_field, dt, n_steps](const Vector& p){
        Vector u = velocity_field->eval(p);
        Matrix gu = velocity_field->grad(p);
        Vector X = p;
        Matrix integral;
        Matrix expintegral = dt * sinch(dt * gu);
        for (int i = 0; i < n_steps; i++){
            integral += expintegral;
            X = p - u * integral;
            gu = velocity_field->grad(X);
            Matrix GX = exp(-dt*gu);
            expintegral = expintegral * GX;
        }
        return X;
    };

    auto grad = [velocity_field, dt, n_steps](const Vector& P){
        Vector u = velocity_field->eval(P);
        Vector X = P;
        Matrix gu = velocity_field->grad(P);
        Matrix GX = exp(-dt*gu );
        Matrix integral;
        Matrix expintegral = dt*sinch(dt*gu);
        Matrix gradvalue = GX;
        for( int i=0;i<n_steps;i++ ){
            integral += expintegral;
            X = P - u*integral;
            GX = exp( -dt*velocity_field->grad(X) );
            expintegral = expintegral * GX;
            gradvalue = gradvalue * GX;
        }
        return gradvalue;
    };
    return funcfield<Vector>(eval, grad);
}





} // end namespace lux