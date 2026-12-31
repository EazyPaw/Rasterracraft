#version 330 core
in vec2 uv;
out vec4 fragmentColor;
uniform sampler2D occlusionTexture;
uniform vec2 resolution, sunPosition, moonPosition;
uniform vec3 sunColor;
uniform float sunVisibility, moonVisibility, twilight, weather, shaftStrength, moonIllumination;
uniform int shaftSamples;
uniform float voxelShafts;

float visibility(vec2 p, float lod) {
    return textureLod(occlusionTexture,vec2(p.x,1-p.y),lod).r;
}

void main() {
    vec2 p=vec2(uv.x,1-uv.y);
    bool solar=sunVisibility>.02;
    vec2 source=(solar?sunPosition:moonPosition)/resolution;
    float body=solar?sunVisibility:moonVisibility*moonIllumination*.30;
    vec3 tint=solar?mix(vec3(1,.98,.88),sunColor,twilight*.85):vec3(.48,.61,1);
    vec2 ray=source-p;
    float distance=length(ray*vec2(resolution.x/resolution.y,1));
    float stepSize=1.0/float(shaftSamples);
    float lod=clamp(log2(max(1.0,length(ray*resolution)*stepSize/4.0))-.5,0.0,3.0);
    vec2 normal=normalize(vec2(-ray.y,ray.x)+vec2(.00001))*.007;
    float energy=0.0, normalization=0.0;
    float attenuation=exp(-distance*2.8*(1-.485*stepSize));
    float attenuationStep=exp(distance*2.8*.97*stepSize);
    for(int i=0;i<shaftSamples;i++) {
        float t=(float(i)+.5)*stepSize;
        vec2 q=p+ray*t*.97;
        float weight=attenuation*(.35+t*.65);
        vec2 spread=normal*(1-t);
        float open=visibility(q,lod);
        if(shaftSamples>24) open=.50*open+.25*(visibility(q+spread,lod)+visibility(q-spread,lod));
        energy+=open*weight;
        normalization+=weight;
        attenuation*=attenuationStep;
    }
    float scatter=pow(energy/max(normalization,.001),3.8)*exp(-distance*1.25);
    if(voxelShafts>.5) {
        float levels=scatter*16;
        scatter=(floor(levels)+smoothstep(.37,.63,fract(levels)))/16;
    }
    fragmentColor=vec4(tint*scatter*body*(1-weather)*(.16+.48*twilight)*shaftStrength,1);
}
