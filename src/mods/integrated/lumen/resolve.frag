#version 330 core
in vec2 uv;
out vec4 fragmentColor;
uniform sampler2D sceneTexture, bloomTexture, guiTexture;
uniform vec4 guiRect;
uniform float guiStrength, bloomStrength;

void main() {
    vec3 scene=texelFetch(sceneTexture,ivec2(gl_FragCoord.xy),0).rgb;
    vec3 glow=texture(bloomTexture,uv).rgb;
    // Compress broad, bright areas while retaining halos around tiny lights.
    float peak=max(glow.r,max(glow.g,glow.b));
    vec3 halo=glow*bloomStrength*6.0/(1.+peak*9.);
    vec3 color=scene+(1.-scene)*halo;
    vec2 q=vec2(uv.x,1.-uv.y)*vec2(textureSize(sceneTexture,0))-guiRect.xy;
    vec4 gui=vec4(0);
    if(guiStrength>.5 && all(greaterThanEqual(q,vec2(0))) && all(lessThan(q,guiRect.zw)))
        gui=texelFetch(guiTexture,ivec2(q),0);
    fragmentColor=vec4(mix(color,gui.rgb,gui.a),1.);
}
