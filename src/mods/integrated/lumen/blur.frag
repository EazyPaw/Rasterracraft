#version 330 core
in vec2 uv;
out vec4 fragmentColor;
uniform sampler2D source;
uniform vec2 offset;
uniform bool expand;

void main() {
    vec2 d=offset, e=vec2(d.x,-d.y);
    vec3 glow=texture(source,uv-d).rgb+texture(source,uv+d).rgb
             +texture(source,uv-e).rgb+texture(source,uv+e).rgb;
    if(expand) {
        // Eight-tap tent across the coarser level. Keep the wide halo while
        // recovering a tighter core at each octave.
        vec2 x=vec2(d.x*2,0), y=vec2(0,d.y*2);
        glow=(glow*2+texture(source,uv+x).rgb+texture(source,uv-x).rgb
                    +texture(source,uv+y).rgb+texture(source,uv-y).rgb)/12.;

    } else {
        glow=glow*.125+texture(source,uv).rgb*.5;
    }
    fragmentColor=vec4(glow,.84);
}
