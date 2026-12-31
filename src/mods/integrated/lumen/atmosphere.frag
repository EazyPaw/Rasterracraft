#version 330 core
in vec2 uv;
out vec4 fragmentColor;
uniform sampler2D sunTexture, moonTexture, cloudTexture;
uniform vec2 resolution, sunPosition, moonPosition;
uniform vec3 skyUpper, skyLower, sunColor;
uniform float daylight, night, twilight, weather, cameraX, cameraY;
uniform int environment;
uniform float sunVisibility, moonVisibility, bloomStrength, moonPhase, moonIllumination;
uniform float cloudTravel, rainbowStrength, timeSeconds;
uniform int detail;

float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1,311.7))) * 43758.5453); }

vec2 voxelCloud(vec2 p) {
    // View the voxel clouds from the side, as a 2.5D world does. A small
    // fixed number of meshes avoids the vanishing-point cloud confetti.
    const vec2 places[8]=vec2[8](vec2(.10,.10),vec2(.70,.17),vec2(.95,.23),vec2(.30,.29),
                               vec2(.51,.36),vec2(.08,.41),vec2(.81,.43),vec2(.39,.47));
    const float scales[8]=float[8](1.25,1.05,.95,.70,.58,.60,.47,.35);
    float mask=0, face=0;
    for(int i=0;i<8;i++) {
        float depth=scales[i];
        float cx=mod(places[i].x+cloudTravel*depth-cameraX*.000008*depth+.24,1.48)-.24;
        vec2 center=vec2(cx,places[i].y+clamp(cameraY-72,-30,30)*.0003*depth);
        float size=resolution.y*.40*depth;
        vec2 q=(p-center)*resolution/size+.5;
        if(all(greaterThanEqual(q,vec2(0))) && all(lessThanEqual(q,vec2(1)))) {
            vec4 model=texture(cloudTexture,vec2((q.x+float(i))/8.0,q.y));
            face=mix(face,model.r,model.a);
            mask=max(mask,model.a);
        }
    }
    return vec2(mask,face);
}

void main() {
    vec2 p=vec2(uv.x,1.0-uv.y);
    vec3 color=mix(skyUpper,skyLower,smoothstep(.0,.85,p.y));
    if(environment!=0) { fragmentColor=vec4(color,0); return; }
    vec2 pixel=p*resolution;
    vec2 delta=(pixel-sunPosition)/resolution.y;
    float distance=length(delta);
    vec3 warmth=mix(vec3(1,.97,.85),sunColor,twilight*.95);
    // Broad sunset aureole + tighter bloom; no regular angular stripe pattern.
    float glow=(exp(-distance*5.2)*(.12+.20*twilight)+exp(-distance*16)*.40+exp(-distance*42)*.44);
    color+=warmth*glow*sunVisibility*(1-weather)*bloomStrength;
    float horizon=exp(-abs(p.y-.66)*5.0)*twilight;
    color=mix(color,sunColor*vec3(1.0,.93,.83),horizon*.18);
    vec2 sunUV=(pixel-sunPosition)/(resolution.y*.46)+.5;
    if(all(greaterThanEqual(sunUV,vec2(0))) && all(lessThanEqual(sunUV,vec2(1)))) {
        vec4 sprite=texture(sunTexture,sunUV);
        color+=sprite.rgb*sprite.a*sunVisibility*(1-weather)*mix(vec3(1),vec3(1,.97,.82),twilight)*1.15;
    }
    vec2 md=(pixel-moonPosition)/resolution.y;
    float lunarHalo=exp(-length(md)*10)*.40+exp(-length(md)*25)*.75;
    lunarHalo+=exp(-floor(max(abs(md.x),abs(md.y))*60)/60*22)*.13;
    color+=vec3(.27,.43,1.0)*lunarHalo*moonVisibility*moonIllumination*bloomStrength*(1-weather);
    vec2 moonUV=(pixel-moonPosition)/(resolution.y*.38)+.5;
    if(all(greaterThanEqual(moonUV,vec2(0))) && all(lessThanEqual(moonUV,vec2(1)))) {
        vec4 sprite=texture(moonTexture,(moonUV+vec2(mod(moonPhase,4),floor(moonPhase/4)))/vec2(4,2));
        color=mix(color,sprite.rgb*1.2,sprite.a*moonVisibility*(1-weather));
    }
    vec2 stars=floor(pixel/3);
    if(night>.001 && hash(stars)>.998) {
        float seed=hash(stars+17);
        float pulse=.86+.14*sin(timeSeconds*(.65+seed)+seed*97.);
        color+=mix(vec3(.68,.82,1.),vec3(1.,.83,.64),hash(stars+23))
               *pow(seed,2.)*night*(1.-weather)*.82*pulse;
    }
    if(rainbowStrength>.001) {
        // Extend the original sky arc around the same center. The viewport
        // and world geometry naturally hide parts of the full circle.
        vec2 center=resolution*vec2(.5,.81);
        float radius=resolution.y*.57;
        float width=resolution.y*.008;
        float band=floor((radius-length(floor(pixel/4.0)*4.0+2.0-center))/width);
        const vec3 spectrum[7]=vec3[7](vec3(1,.29,.26),vec3(1,.60,.24),vec3(1,.88,.38),
            vec3(.39,.86,.48),vec3(.31,.68,1),vec3(.43,.43,.95),vec3(.72,.43,.89));
        float strength=rainbowStrength*daylight*sunVisibility;
        if(band>=0 && band<7) color=mix(color,spectrum[int(band)],strength*.55);
        float radial=(radius-length(pixel-center))/width;
        float edge=max(-radial,radial-7.0);
        float halo=.13*exp(-max(0,edge)*1.0)+.06*exp(-max(0,edge)*.31);
        float hue=clamp(radial-.5,0,6);
        vec3 spectralGlow=mix(spectrum[int(hue)],spectrum[min(6,int(hue)+1)],fract(hue));
        color+=spectralGlow*halo*strength*bloomStrength;
    }
    vec2 model=voxelCloud(p);
    float cloud=model.x;
    float top=clamp((model.y-.72)/.28,0,1);
    float towardsSun=exp(-distance*1.8);
    vec3 lit=mix(vec3(.98,.99,1.0),mix(sunColor,vec3(1,.89,.65),towardsSun*.35),twilight);
    vec3 shade=mix(vec3(.66,.76,.88),sunColor*vec3(.72,.60,.70),twilight);
    vec3 cloudColor=mix(shade,lit,.35+top*.65);
    cloudColor*=mix(.25,1.0,max(max(daylight,sunVisibility*.95),twilight*.68));
    vec3 lunarCloud=mix(vec3(.065,.12,.29),vec3(.18,.29,.59),top);
    cloudColor=mix(cloudColor,lunarCloud*(.70+.30*moonIllumination),night);
    cloudColor=mix(cloudColor,vec3(.23,.27,.33)*max(.22,daylight)*(.65+top*.35),weather*.94);
    // A warm edge on the sunward side of voxel clouds.
    vec2 towards=normalize((sunVisibility>.02?sunPosition:moonPosition)-pixel+vec2(.01))/resolution;
    float edge=0.;
    if(cloud>.01 && detail>0) {
        edge=cloud*(1.-voxelCloud(p+towards*3.).x);
        if(detail>1) {
            float silver=1.-voxelCloud(p+towards*11.).x;
            cloudColor+=warmth*silver*(.035+.13*twilight)*sunVisibility*(1.-weather);
        }
    }
    cloudColor+=warmth*edge*(.10+.15*twilight)*sunVisibility*(1-weather);
    cloudColor+=vec3(.10,.22,.47)*edge*moonVisibility*moonIllumination*.30*(1-weather);
    color=mix(color,cloudColor,cloud*.96);
    // Stable sub-LSB dither limits banding along the twilight gradient.
    color+=(fract(52.982*fract(dot(gl_FragCoord.xy,vec2(.06711,.00584))))-.5)/255.;
    fragmentColor=vec4(clamp(color,0,1),cloud*.94);
}
