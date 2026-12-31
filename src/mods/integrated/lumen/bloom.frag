#version 330 core
in vec2 uv;
out vec4 fragmentColor;
uniform sampler2D blocksTexture, terrainTexture, emitterTexture, shadowTexture;
uniform vec2 resolution, atlasOrigin, atlasSize, footprint;
uniform vec4 terrainRect;
uniform float blockSize, threshold;
uniform bool screenBloom;
uniform sampler2D sceneTexture;

vec3 highlight(vec2 coord) {
    vec3 rgb=texture(sceneTexture,coord).rgb;
    float luma=dot(rgb,vec3(.2126,.7152,.0722));
    float peak=max(rgb.r,max(rgb.g,rgb.b));
    // Saturated flames keep their warm core. A soft knee avoids popping.
    float brightness=mix(luma,peak,.40);
    float weight=smoothstep(threshold-.10,threshold+.04,brightness);
    // Small warm highlights lose energy quickly during reduction.
    float warm=smoothstep(.1,.5,rgb.r-rgb.b)*smoothstep(.76,.96,rgb.r);
    return rgb*weight*weight*(1.+warm*8.);
}

// The mask is in world coordinates, while visibility is sampled from the
// just-rendered frame. A covered lamp contributes no light to the blur.
vec3 emission(vec2 pixel) {
    vec2 atlas=(pixel-atlasOrigin)/atlasSize;
    float index=round(texture(shadowTexture,atlas).r*255.);
    if(index<.5) return vec3(0);
    vec2 tile=fract((pixel-atlasOrigin)/blockSize);
    vec2 sprite=vec2(mod(index,16.),floor(index/16.));
    vec3 energy=texture(emitterTexture,(sprite+tile)/16.).rgb;
    vec2 q=pixel-terrainRect.xy;
    float cover=0.;
    if(all(greaterThanEqual(q,vec2(0))) && all(lessThan(q,terrainRect.zw)))
        cover=texelFetch(terrainTexture,ivec2(q),0).a;
    vec4 surface=texture(blocksTexture,vec2(pixel.x/resolution.x,1.-pixel.y/resolution.y));
    float value=max(surface.r,max(surface.g,surface.b));
    return energy*(1.+2.*smoothstep(.15,.55,energy.r-energy.b))*(1.-cover)*smoothstep(.02,.38,value)*surface.a;
}
void main() {
    if(screenBloom) {
        vec2 a=.25*footprint/resolution, b=vec2(a.x,-a.y);
        vec3 energy=highlight(uv-a)+highlight(uv+a)+highlight(uv-b)+highlight(uv+b);
        fragmentColor=vec4(.25*energy,1.);
        return;
    }
    vec2 p=vec2(uv.x,1.-uv.y)*resolution;
    vec2 d=.25*footprint;
    vec3 e=emission(p+d)+emission(p-d)+emission(p+vec2(d.x,-d.y))+emission(p+vec2(-d.x,d.y));
    fragmentColor=vec4(e*.25,1.);
}
