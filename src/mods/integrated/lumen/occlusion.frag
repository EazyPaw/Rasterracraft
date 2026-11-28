#version 330 core
in vec2 uv;
out float transmission;
uniform sampler2D atmosphereTexture, sceneryTexture, blocksTexture, occluderTexture, underlayTexture;
uniform vec4 occluderRect, underlayRect;
uniform vec2 resolution, maskSize;

float layerAlpha(sampler2D image, vec4 rect, vec2 pixel) {
    vec2 q=pixel-rect.xy;
    if(any(lessThan(q,vec2(0))) || any(greaterThanEqual(q,rect.zw))) return 0;
    return texelFetch(image,ivec2(q),0).a;
}

void main() {
    // Each mask texel integrates the native pixels it covers. Sampling just
    // the center makes leaf holes flicker between fully occluded and fully open.
    ivec2 start=ivec2(gl_FragCoord.x,maskSize.y-gl_FragCoord.y)*4;
    vec2 end=vec2(start)+4;
    bool hasOccluders=all(lessThan(vec2(start),occluderRect.xy+occluderRect.zw)) && all(greaterThan(end,occluderRect.xy));
    bool hasUnderlay=all(lessThan(vec2(start),underlayRect.xy+underlayRect.zw)) && all(greaterThan(end,underlayRect.xy));
    float coverage=0;
    if(!hasOccluders && !hasUnderlay && all(lessThanEqual(end,resolution))) {
        // Four bilinear alpha samples integrate all sixteen native texels.
        vec2 q=(vec2(start)+1)/resolution;
        q.y=1-q.y;
        vec2 stepUV=2/resolution;
        coverage=.25*(texture(blocksTexture,q).a+texture(blocksTexture,q+vec2(stepUV.x,0)).a
                 +texture(blocksTexture,q-vec2(0,stepUV.y)).a+texture(blocksTexture,q+vec2(stepUV.x,-stepUV.y)).a);
    } else {
        float count=0;
        for(int y=0;y<4;y++) {
            for(int x=0;x<4;x++) {
                vec2 pixel=vec2(start+ivec2(x,y))+.5;
                if(any(greaterThanEqual(pixel,resolution))) continue;
                float solid=texelFetch(blocksTexture,ivec2(pixel.x,resolution.y-pixel.y),0).a;
                if(hasOccluders) solid=max(solid,layerAlpha(occluderTexture,occluderRect,pixel));
                if(hasUnderlay) solid=max(solid,layerAlpha(underlayTexture,underlayRect,pixel));
                coverage+=solid;
                count+=1;
            }
        }
        coverage/=max(count,1);
    }
    float cloud=texture(atmosphereTexture,uv).a;
    float landscape=texture(sceneryTexture,vec2(uv.x,1-uv.y)).a;
    transmission=(1-coverage)*(1-cloud)*(1-landscape*.96);
}
