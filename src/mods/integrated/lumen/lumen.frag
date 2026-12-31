#version 330 core
in vec2 uv;
out vec4 fragmentColor;
uniform sampler2D terrainTexture, sceneryTexture, shadowTexture, bloomTexture, guiTexture, blocksTexture;
uniform sampler2D atmosphereTexture, shaftsTexture, waterTexture;
uniform sampler2D underlayTexture, accessTexture;
uniform sampler2D wetTexture, cornerTexture;
uniform float lightWeight;
uniform sampler2D emitterTexture;
uniform float rainStrength, caustics, bloomActive;
uniform int detail;
uniform sampler2D fluidFrames;
uniform float rainWaterEnabled, windStrength, thunderStrength;
uniform vec2 cameraPixel;
uniform sampler2D fogTexture;
uniform int fogCount;
uniform vec4 fogShapes[32];
uniform vec2 fogSources[32];
uniform vec2 rainTravel;
uniform vec4 underlayRect, terrainRect, guiRect;
uniform vec2 endFogOrigin;
uniform float vignette, shaftsActive;
uniform float blockSize, waterEnabled, bloomStrength, cameraY, moonIllumination;
uniform vec2 resolution, atlasOrigin, atlasSize, sunPosition, moonPosition, bowPivot;
uniform float bowScale;
uniform float rimWidth;
uniform bool silverRim;
uniform float guiStrength;
uniform float sunElevation, shadowStrength, sceneryBrightness;
uniform float gradeSaturation, gradeContrast, gradeExposure, gradeTemperature, gradeTint, gradeToneMapping;
uniform vec3 skyUpper, skyLower, sunColor;
uniform float timeSeconds, daylight, night, twilight, weather, cameraX;
uniform int environment;
uniform float sunVisibility, moonVisibility;
uniform float nauseaStrength, blindnessStrength, nightVisionStrength;

float square(float x) { return x*x; }
float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1,311.7))) * 43758.5453); }
float stormFog(vec2 world) {
    // Independent volumes: common wind, individual depth/speed/size and overlap.
    // Fixed world-space periods keep camera movement from respawning the puffs.
    vec2 screen=(world-cameraPixel)/blockSize;
    const vec2 period=vec2(288,144);
    float transmission=1.0;
    for(int i=0;i<fogCount;i++) {
        vec4 shape=fogShapes[i];
        vec2 delta=mod(screen-shape.xy+period*.5,period)-period*.5;
        vec2 q=delta*shape.zw+.5;
        if(all(greaterThan(q,vec2(0))) && all(lessThan(q,vec2(1)))) {
            float id=fogSources[i].x;
            vec2 tile=vec2(mod(id,8),floor(id/8));
            float density=texture(fogTexture,(tile+q)/vec2(8,4)).r;
            transmission*=1.0-density*fogSources[i].y;
        }
    }
    return 1.0-transmission;
}
vec3 atmosphere(vec2 p) { return texture(atmosphereTexture,vec2(p.x,1.0-p.y)).rgb; }
vec4 layerPixel(sampler2D image, vec4 rect, vec2 pixel) {
    vec2 q=pixel-rect.xy;
    if(any(lessThan(q,vec2(0))) || any(greaterThanEqual(q,rect.zw))) return vec4(0);
    return texelFetch(image,ivec2(q),0);
}
vec4 distantScene(vec2 p) {
    vec4 hills=texture(sceneryTexture,p);
    hills.rgb*=sceneryBrightness;
    return hills;
}
vec3 edgeReflection(vec2 p, bool solar) {
    vec2 source=solar?sunPosition:moonPosition;
    float depth=max(0,(p.y*resolution.y-source.y)/resolution.y);
    float width=resolution.y*(.055+depth*.16);
    float noon=solar?smoothstep(.40,.88,sunElevation):0;
    width*=1+noon*2.2;
    float offset=p.x*resolution.x-source.x;
    float core=exp(-square(offset/max(1,width)));
    float shoulder=exp(-square(offset/max(1,width*2.6)));
    // A rough surface has a broad reflection lobe, concentrated below the
    // actual sun/moon. Warm chromatic highlights replace the flat gray rim.
    float highlight=core*.80+shoulder*.20;
    vec3 tint=solar?mix(vec3(1,.91,.42),vec3(1,.36,.045),twilight):vec3(.18,.48,1);
    vec3 fill=solar?mix(vec3(.060,.066,.025),vec3(.075,.026,.005),twilight):vec3(.006,.019,.045);
    if(solar) fill=mix(fill,vec3(.13,.13,.060),noon);
    return fill+tint*highlight*(solar?mix(.58,.22,noon):.42);
}
float materialReflection(vec2 p, vec4 pixel) {
    // Compare original sharp material samples locally. Ratios remove most
    // slow baked lighting/tint changes without uploading a second full atlas.
    // One texture pixel = 1/16 block; never blur the scene or use screen noise.
    if(detail==0) return 1.;
    vec2 q=vec2(p.x,1-p.y);
    vec2 stepUV=vec2(max(1,blockSize/16))/resolution;
    vec4 nearby=texture(blocksTexture,q+vec2(stepUV.x,0))
               +texture(blocksTexture,q-vec2(stepUV.x,0))
               +texture(blocksTexture,q+vec2(0,stepUV.y))
               +texture(blocksTexture,q-vec2(0,stepUV.y));
    vec3 albedo=pixel.rgb/max(pixel.a,.001);
    vec3 average=nearby.rgb/max(nearby.a,.001);
    float local=dot(average,vec3(.2126,.7152,.0722));
    float luma=dot(albedo,vec3(.2126,.7152,.0722));
    return clamp(pow((luma+.012)/(local+.012),1.5),.28,1.85);
}
vec3 reflectWater(vec3 color, vec2 p, vec2 atlas) {
    vec4 water=texture(waterTexture,atlas);
    if(water.a<.5 || water.b<.04 || waterEnabled<.5 || environment!=0 || (rainWaterEnabled<.5 && weather>.01)) return color;
    float top=atlasOrigin.y+water.g*blockSize;
    float depth=p.y*resolution.y-top;
    if(depth<0 || depth>blockSize*6 || top<0) return color;
    float exposure=water.b*(1-weather*.85);
    vec2 worldPixel=p*resolution+vec2(cameraX,-cameraY*blockSize);
    // Coarse horizontal wavelets are stable in world space across tile seams.
    vec2 cell=floor(worldPixel/vec2(5,3));
    float wave=sin(cell.y*.87+timeSeconds*1.55)+sin(cell.y*.31-timeSeconds*.8+cell.x*.08)*.55;
    vec2 reflected=vec2(p.x+wave*.006,(2*top-p.y*resolution.y)/resolution.y);
    vec3 reflection=atmosphere(clamp(reflected,vec2(.001),vec2(.999)));
    if(detail==0) return mix(color,reflection,.12*exposure*exp(-depth/blockSize));
    vec4 hills=distantScene(clamp(reflected,vec2(.001),vec2(.999)));
    reflection=mix(reflection,hills.rgb,hills.a*.30);
    vec4 object=layerPixel(terrainTexture,terrainRect,clamp(reflected,vec2(.001),vec2(.999))*resolution);
    reflection=mix(reflection,object.rgb,object.a*.60);
    float fade=exp(-depth/(blockSize*1.55))*(1.-smoothstep(3.,6.,depth/blockSize));
    color=mix(color,reflection*vec3(.72,.83,.96),(.16+.16*twilight)*exposure*fade);
    bool solar=sunVisibility>.02;
    vec2 source=solar?sunPosition:moonPosition;
    float body=solar?sunVisibility:moonVisibility*moonIllumination*.65;
    vec2 originalSource=source/resolution;
    body*=(1-texture(atmosphereTexture,vec2(originalSource.x,1-originalSource.y)).a*.80);
    body*=(1-texture(sceneryTexture,originalSource).a);
    float bankLeft=atlasOrigin.x+water.r*blockSize;
    float bankRight=bankLeft+water.a*blockSize;
    source.x=clamp(source.x,mix(bankLeft,bankRight,.23),mix(bankLeft,bankRight,.77));
    vec3 tint=solar?mix(vec3(.88,.95,1),vec3(1,.64,.18),twilight):vec3(.57,.73,1);
    float width=resolution.y*(.023+depth/resolution.y*.07);
    float offset=(p.x*resolution.x-source.x)+wave*resolution.y*.009;
    float path=exp(-square(offset/max(1,width)));
    float ripple=pow(max(0.0,sin(cell.y*1.87+timeSeconds*1.8+sin(cell.x*.43)*1.1)),7);
    float breakup=.35+.65*smoothstep(-.6,.7,sin(cell.x*.67+cell.y*.37-timeSeconds*.7));
    float glint=path*(.05+ripple*1.5)*breakup*fade*body*exposure;
    float broad=exp(-square(offset/max(1,width*2.4)))*fade*body*exposure;
    color+=tint*(glint*(.85+.80*bloomStrength)+broad*.07*bloomStrength);
    color+=mix(vec3(.86,.94,1),vec3(1,.96,.62),twilight)*pow(path*ripple*breakup,3)*fade*body*exposure*.65;
    return color;
}
// Two crossing networks of shallow-water caustics in world texels.
// The phase stays attached to the reef when the camera moves.
float causticLight(vec2 p) {
    vec2 q=floor(p*16.)/16.;
    float t=timeSeconds*.72;
    float a=sin(q.x*3.7+sin(q.y*2.5+t)+t)+sin(q.y*4.1+q.x*.9-t);
    float b=sin(q.x*2.1-q.y*3.+t)+cos(q.y*3.9+sin(q.x*3.-t));
    return pow(max(0.,1.-abs(a*b)*1.8),4.);
}
vec4 materialFrame(vec2 tile, float row, float frame) {
    return texture(fluidFrames,vec2((tile.x+frame)*.5,(tile.y+row)/3.));
}
vec3 scene(vec2 p) {
    vec2 pivot=bowPivot/resolution;
    p=pivot+(p-pivot)/max(bowScale,1.0);
    vec2 pixel=p*resolution;
    vec2 screenUV=vec2(p.x,1.0-p.y);
    vec4 sky=texture(atmosphereTexture,screenUV);
    vec3 color=sky.rgb;
    vec4 scenery=distantScene(p);
    color=mix(color,scenery.rgb,scenery.a);
    vec4 underlay=layerPixel(underlayTexture,underlayRect,pixel);
    color=mix(color,underlay.rgb,underlay.a);
    vec2 atlas=(pixel-atlasOrigin)/atlasSize;
    bool inAtlas=all(greaterThanEqual(atlas,vec2(0))) && all(lessThanEqual(atlas,vec2(1)));
    vec4 blocks=texture(blocksTexture,screenUV);
    vec4 field=inAtlas?texture(wetTexture,atlas):vec4(0);
    vec4 cellData=texture(shadowTexture,atlas);
    vec2 tile=fract((pixel-atlasOrigin)/blockSize);
    float material=round(field.a*255.);
    float sourceAlpha=0.;
    if(cellData.r>0.) {
        float index=round(cellData.r*255.);
        vec2 sprite=vec2(mod(index,16.),floor(index/16.));
        sourceAlpha=texture(emitterTexture,(sprite+tile)/16.).a;
    }
    if((material==1. || material==2.) && blocks.a>.001) {
        vec3 base=materialFrame(tile,material,0.).rgb;
        vec3 frame=materialFrame(tile,material,1.).rgb;
        blocks.rgb*=frame/max(base,vec3(1./255.));
    }
    vec2 light=texture(accessTexture,atlas).rg;
    if(lightWeight>=0. && blocks.a>.001) {
        vec2 extent=atlasSize/blockSize;
        vec2 levels=texture(cornerTexture,(atlas*extent-.5)/(extent-1.)).rg;
        float skyLight=levels.r*lightWeight;
        float brightness=clamp(skyLight+levels.g,cellData.b*sourceAlpha,1.);
        float ratio=skyLight/max(.001,skyLight+levels.g);
        vec3 tint=mix(vec3(1.,.78,.47),skyLower,ratio);
        tint/=max(.01,dot(tint,vec3(.299,.587,.114)));
        float saturation=brightness*(1.-brightness)*4.;
        blocks.rgb*=mix(vec3(brightness),min(vec3(1.),brightness*tint),saturation);
    }
    bool flooded=field.g>.01 && (field.g>.95 || tile.y>=1.-round(field.g*(255./200.)*blockSize)/blockSize);
    if(flooded && blocks.a>.001) {
        vec4 current=materialFrame(tile,0.,1.);
        if(field.g>.95) {
            vec4 reference=materialFrame(tile,0.,0.);
            blocks.rgb*=current.rgb/max(reference.rgb,vec3(1./255.));
        } else {
            if(material==1.) blocks.rgb=max(blocks.rgb,materialFrame(tile,1.,1.).rgb*.92);
            float waterLight=max(light.r*(.16+.84*daylight),texture(accessTexture,atlas).a);
            vec3 waterColor=current.rgb*vec3(.58,1.04,.91)*waterLight;
            blocks.rgb=mix(blocks.rgb,waterColor,current.a*(material==1.?.42:.65));
        }
    }
    // Deep water attenuates transmitted sky. The foreground remains sharp.
    if(flooded && environment==0) {
        vec4 pool=texture(waterTexture,atlas);
        float depth=max(0.,(pixel.y-atlasOrigin.y)/blockSize-pool.g);
        float deep=1.-exp(-depth*.22);
        color=mix(color,vec3(.025,.16,.27)*(.18+.82*daylight),deep*.94);
        blocks.rgb*=mix(vec3(1),vec3(.54,.86,.91),deep);
        if(field.g>.95) {
            // Prefer turquoise in sunlit shallows and indigo at depth.
            float shallow=exp(-depth*.16)*light.r*daylight;
            blocks.rgb+=vec3(.0,.16,.045)*shallow*blocks.a;
            blocks.b*=1.-.14*deep;
        }
        if(caustics>.5 && light.r>.04 && daylight>.05) {
            float rays=causticLight((pixel+cameraPixel-resolution*.5)/blockSize);
            blocks.rgb+=vec3(.022,.064,.075)*rays*blocks.a*light.r*daylight*(1.-weather);
        }
    }
    color=color*(1.0-blocks.a)+blocks.rgb;
    if(inAtlas && environment==0 && waterEnabled>.5) color=reflectWater(color,p,atlas);
    vec4 terrain=layerPixel(terrainTexture,terrainRect,pixel);
    if(inAtlas && rainStrength>.001 && environment==0 && blocks.a>.01 && terrain.a<.99) {
        float wet=field.r*rainStrength;
        if(wet>.001) {
            // A shallow, rough top-plane reflection. Nearest material pixels
            // modulate the puddles; occupied foreground cells use the same
            // exposure mask as rear cells, independent of inside-block light.
            float depth=fract(atlas.y*atlasSize.y/blockSize);
            float face=1-smoothstep(.07,.38,depth);
            float top=(p.y*resolution.y-depth*blockSize)/resolution.y;
            vec2 sampleUV=vec2(p.x,clamp(2*top-p.y,.001,.999));
            vec3 reflected=atmosphere(sampleUV);
            vec4 hills=distantScene(sampleUV);
            reflected=mix(reflected,hills.rgb,hills.a*.25);
            float material=materialReflection(p,blocks);
            float rough=clamp(material*.55,.12,1.0);
            float ripple=sin(floor((p.x*resolution.x+cameraX)/max(1,blockSize/16))*1.7+timeSeconds*3.2);
            float amount=wet*face*blocks.a*(.10+rough*.19);
            color=mix(color,reflected,amount);
            color+=vec3(.13,.17,.21)*wet*face*rough*blocks.a*(.7+.3*ripple)*(.25+.75*daylight);
        }
    }
    color=mix(color,terrain.rgb,terrain.a);
    float geometry=1-(1-blocks.a)*(1-terrain.a);
    vec2 vignetteOffset=p*2-1;
    color*=1-vignette*clamp(dot(vignetteOffset,vignetteOffset)*.62-.15,0,1);
    float exposure=0;
    float shaftAccess=1;
    float frontPlane=0;
    if(inAtlas) {
        exposure=light.r;
        shaftAccess=cellData.a;
        int edges=int(round(cellData.g*255.));
        float crease=0.;
        if((edges&1)!=0) crease=max(crease,1.-tile.x*3.);
        if((edges&2)!=0) crease=max(crease,1.-tile.y*3.);
        if((edges&4)!=0 && detail>0) crease=max(crease,1.-(1.-tile.x)*4.);
        float contact=crease*crease*shadowStrength*.24*blocks.a*(1.-terrain.a);
        vec3 tint=environment==-1 ? vec3(1,.975,.95) : vec3(1,.99-.035*twilight,.98-.10*twilight);
        color*=tint*(1.-contact)*(1.-.20*thunderStrength*exposure);
        frontPlane=texelFetch(accessTexture,ivec2(atlas*textureSize(accessTexture,0)),0).b;
        color*=1.-(1.-light.g)*blocks.a*(1.-terrain.a)*(1.-frontPlane)*.23*shadowStrength*daylight;
        if(bloomActive>.5 && terrain.a<1.) {
            vec3 glow=texture(bloomTexture,screenUV).rgb;
            color+=glow*bloomStrength*6.5*(1.-sourceAlpha)*(1.-terrain.a)*(1.-min(color,vec3(1.))*.65);
        }
    }
    if(environment==1) {
        // In this side-on view the rear plane is deeper, as are the edges
        // of the view away from the player. Fog leaves texture pixels sharp.
        vec2 distanceFromPlayer=(pixel-endFogOrigin)/blockSize;
        float distance=length(distanceFromPlayer*vec2(1.0,.78));
        float nearest=max(terrain.a,blocks.a*frontPlane);
        float mist=1-exp(-.085*(distance+mix(6.8,1.7,nearest)));
        float layer=.5+.5*sin(distanceFromPlayer.y*.33+sin((pixel.x+cameraX)/blockSize*.19)+timeSeconds*.15);
        vec3 fog=mix(vec3(.175,.081,.255),vec3(.36,.17,.44),smoothstep(.06,.91,p.y)*.75+layer*.25);
        float coverage=max(geometry,underlay.a);
        color+=vec3(.055,.022,.090)*coverage*(1-mist);
        color=mix(color,fog,mist*(.22+.78*coverage));
    }
    if(shaftsActive>.5) {
        // Light is integrated at low resolution. Apply the actual silhouette
        // here so coarse voxels and filtering never enlarge moving shadows.
        float local=max(max(blocks.a,underlay.a),terrain.a);
        float direct=(1-sky.a)*(1-scenery.a*.96)*(1-local);
        color+=texture(shaftsTexture,screenUV).rgb*mix(.30,1.0,direct)*(1-local)*shaftAccess;
    }
    if(environment==0) color+=vec3(.016,.035,.078)*geometry*exposure*night*moonIllumination*(1-weather);
    if(environment==0 && rimWidth>0. && sunVisibility>.01 && exposure>.02) {
        vec4 above=texture(blocksTexture,vec2(p.x,1-p.y+rimWidth/resolution.y));
        float rim=max(0.0,blocks.a-above.a)*(1-terrain.a);
        if(rim>0) color+=edgeReflection(p,true)*rim*materialReflection(p,blocks)*sunVisibility*(1-weather)*sqrt(exposure);
    }
    if(environment==0 && rimWidth>0. && night>.01) {
        float top=texture(blocksTexture,vec2(p.x,1-p.y+rimWidth/resolution.y)).a;
        float side=texture(blocksTexture,vec2(p.x+rimWidth/resolution.x,1-p.y)).a;
        float rim=max(0.0,blocks.a-min(top,side))*(1-terrain.a);
        if(rim>0) {
            vec3 reflected=edgeReflection(p,false);
            float sky=sqrt(exposure);
            if(silverRim && cellData.b==0.) {
                // Sample the exposed side of a solid silhouette. Inside the
                // opaque cell skylight itself often falls to zero.
                vec2 above=atlas-vec2(0.,blockSize/atlasSize.y);
                float skylight=texture(accessTexture,above).r;
                sky=max(sky,smoothstep(.12,.94,skylight));
                float facing=max(0.,blocks.a-top);
                reflected=reflected*.8+vec3(.50,.64,.81)*mix(.40,1.,facing);
            }
            color+=reflected*rim*materialReflection(p,blocks)*night*moonIllumination*(1-weather)*sky;
        }
    }
    if(rainStrength>.001 && environment==0 && field.b>.001) {
        vec2 world=floor(p*resolution+cameraPixel);
        float slope=windStrength;
        vec2 q=world-rainTravel*blockSize;
        q.x-=q.y*slope;
        vec2 spacing=vec2(max(6,blockSize*.28),blockSize*1.8);
        vec2 cell=floor(q/spacing), pos=mod(q,spacing);
        float random=hash(cell);
        float length=blockSize*(.32+hash(cell+7)*.65);
        float offset=1+random*(spacing.x-3);
        float along=mod(pos.y-hash(cell+31)*spacing.y,spacing.y);
        float streak=(1-step(max(.65,blockSize/160),abs(pos.x-offset)))*(1-step(length,along));
        float alpha=streak*(.05+hash(cell+17)*.10)*rainStrength*field.b*mix(.35,1,along/max(1,length));
        float illumination=(.055+.65*daylight)*exposure;
        illumination=max(illumination,min(.7,dot(color,vec3(.21,.72,.07))*.8));
        color=mix(color,vec3(.90,.95,1)*illumination,alpha);
        if(detail>0 && thunderStrength>.01) {
            float fog=stormFog(world)*thunderStrength*exposure*field.b*(.25+.75*smoothstep(.15,.75,p.y));
            color=mix(color,mix(skyLower,vec3(.49,.53,.56)*(.15+.85*daylight),.70),fog);
        }
    }
    return color;
}
vec3 grade(vec3 color) {
    vec3 gain=vec3(1)+gradeTemperature*vec3(.12,.015,-.14)+gradeTint*vec3(.065,-.09,.065);
    color=max(vec3(0),color*gain*exp2(gradeExposure));
    vec3 tone=clamp(color*(2.51*color+.03)/(color*(2.43*color+.59)+.14),0,1);
    color=mix(color,tone,gradeToneMapping);
    float luma=dot(color,vec3(.2126,.7152,.0722));
    color=mix(vec3(luma),color,gradeSaturation);
    return clamp((color-.5)*gradeContrast+.5,0,1);
}
vec2 nauseaUv(vec2 p) {
    if(nauseaStrength<0.0001) return p;
    vec2 center=p-0.5;
    float radius=length(center*vec2(resolution.x/resolution.y,1));
    float wave=sin(radius*24.0-timeSeconds*4.2);
    float angle=(sin(timeSeconds*1.85)*0.055+wave*0.018*(1.0-min(radius,1.0)))*nauseaStrength;
    float s=sin(angle),c=cos(angle);
    center=mat2(c,-s,s,c)*center;
    center*=1.0+wave*0.018*nauseaStrength;
    center.x+=sin(p.y*18.0+timeSeconds*2.8)*0.006*nauseaStrength;
    center.y+=cos(p.x*16.0-timeSeconds*2.4)*0.005*nauseaStrength;
    return clamp(center+0.5,0.001,0.999);
}
void main() {
    vec2 p=vec2(uv.x,1.0-uv.y);
    vec2 warped=nauseaUv(p);
    vec3 color=scene(warped);
    if(nauseaStrength>0.0001) {
        vec2 direction=warped-0.5;
        vec2 offset=direction*inversesqrt(max(dot(direction,direction),0.0001))*0.0035*nauseaStrength;
        color.r=scene(clamp(warped+offset,0.001,0.999)).r;
        color.b=scene(clamp(warped-offset,0.001,0.999)).b;
    }
    color=grade(color);
    if(nightVisionStrength>0.0001 && blindnessStrength<0.0001) {
        float luma=dot(color,vec3(0.2126,0.7152,0.0722));
        float mask=1.0-smoothstep(0.05,0.55,luma);
        vec3 lifted=color*min(pow(max(luma,0.0),0.7)/max(luma,0.0001),6.0);
        float lum2=dot(lifted,vec3(0.2126,0.7152,0.0722));
        lifted=mix(lifted,mix(vec3(lum2),lifted,1.25),mask);
        lifted=mix(color,lifted,mask)*mix(vec3(1),vec3(0.96,1.03,0.94),mask);
        color=mix(color,clamp(lifted,0.0,1.0),nightVisionStrength);
    }
    if(blindnessStrength>0.0001) {
        float distance=length((p-0.5)*vec2(resolution.x/resolution.y,1));
        float inner=mix(0.38,0.085,blindnessStrength);
        float outer=inner+mix(0.34,0.16,blindnessStrength);
        color*=1.0-0.38*blindnessStrength;
        color=mix(color,vec3(0),smoothstep(inner,outer,distance)*min(1.0,blindnessStrength*1.12));
    }
    vec4 gui=guiStrength>.5?layerPixel(guiTexture,guiRect,p*resolution):vec4(0);
    fragmentColor=vec4(mix(clamp(color,0.0,1.0),gui.rgb,gui.a),1.0);
}
