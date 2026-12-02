#include "advection.h"



namespace lux{


vspf advect_cm(const vspf& dens, const vspv& cm, float dt){
    auto gx = make_warp_field(dens, cm * make_constant<float>(dt));
    return gx;
}

vspv gradient_stretch(const vspv& velocity_field, float timestep, int n_steps){
    //float dt = dt / pow(2, n_steps);
    const double dt = timestep/(n_steps+1);
    auto eval = [&](const Vector& p){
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

    auto grad = [&](const Vector& P){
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