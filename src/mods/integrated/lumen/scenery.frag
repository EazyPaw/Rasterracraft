#version 330 core
out vec4 fragmentColor;
uniform sampler2D materialTexture, fieldsTexture;
uniform vec4 rect;
uniform int tileSize, ceiling;
uniform vec3 lowerFog, upperFog, light;
uniform float fog, storm;

void main() {
    ivec2 p=ivec2(gl_FragCoord.xy-rect.xy);
    int bottom=textureSize(materialTexture,0).y-1;
    if(p.y>bottom) p=ivec2(0,bottom);
    vec4 material=texelFetch(materialTexture,p,0);
    vec2 fields=texelFetch(fieldsTexture,p/tileSize,0).rg;
    float altitude=float(ceiling-1)-float(p.y)/float(tileSize);
    float vertical=clamp((altitude-66)/105,0,1);
    vec3 haze=mix(lowerFog,upperFog,vertical);
    float amount=clamp(fog+(1-vertical)*.07,0,.91);
    amount=1-(1-amount)*(1-fields.y*storm*(.64+fog*.30));
    vec3 rgb=material.rgb*255*light*fields.x*(1-amount)+haze*amount;
    fragmentColor=vec4(floor(clamp(rgb+.00001,0,255))/255,material.a);
}
