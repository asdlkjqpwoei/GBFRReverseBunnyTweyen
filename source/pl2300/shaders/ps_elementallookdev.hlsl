// Register layout and blend behaviour of the local Element material pass.
cbuffer ParamBuffer : register(b4) { float4 Params[7]; }
cbuffer CutCharacterMaterialDataBuf : register(b6) { float4 Scene[21]; }
cbuffer CharacterShaderParam : register(b7) { float4 g_CharacterParam; }
cbuffer CamParam_HPixel_Buffer : register(b13) { float4 g_CameraParam; float4 g_CameraVec; float4 g_CameraParam2; }
Texture2D<float4> g_AlbedoMap : register(t0);
Texture2D<float4> g_NormalMap : register(t1);
Texture2D<float4> g_Mask1 : register(t5);
Texture2D<float4> g_Mask3 : register(t6);
Texture2D<float4> VolumeCloudAlphaMaskTexture : register(t7);
Texture2D<float4> g_BooleanMask : register(t8);
StructuredBuffer<uint> g_InstanceParam : register(t27);
SamplerState ModelSampler : register(s0);

struct Input
{
    sample noperspective float4 Position : SV_Position;
    float4 UV : TEXCOORD0;
    float4 World : TEXCOORD1;
    float4 Normal : TEXCOORD2;
    float4 Tangent : TEXCOORD3;
    float4 Bitangent : TEXCOORD4;
    float4 Extra6 : TEXCOORD6;
    float4 Extra7 : TEXCOORD7;
    nointerpolation uint Index : PARAM_INDEX;
    bool Facing : SV_IsFrontFace;
};

float3 Hue(float3 C)
{
    float Hi = max(max(C.x,C.y),C.z);
    float Diff = max(Hi-min(min(C.x,C.y),C.z),.001);
    float3 Angles = mad((C.yzx-C.zxy)/Diff,60.0,float3(0,120,240));
    return float3(Hi==C.x ? Angles.x : Hi==C.y ? Angles.y : Hi==C.z ? Angles.z : 0, Diff/Hi, Hi);
}

float3 Color(float3 HSV)
{
    float H=HSV.x;
    float Hi=HSV.z;
    float Lo=mad(-HSV.y,Hi,Hi);
    float Delta=max(Hi-Lo,.001);
    float3 Up=mad((H-float3(0,120,240))*Delta,1.0/60.0,Lo);
    float3 Down=mad((float3(120,240,360)-H)*Delta,1.0/60.0,Lo);
    return H<60 ? float3(Hi,Up.x,Lo) :
           H<120 ? float3(Down.x,Hi,Lo) :
           H<180 ? float3(Lo,Hi,Up.y) :
           H<240 ? float3(Lo,Down.y,Hi) :
           H<300 ? float3(Up.z,Lo,Hi) : float3(Hi,Down.z,0);
}

float Cloud(float4 Position)
{
    static const int Dither[16]={0,8,2,10,12,4,16,6,3,11,1,9,15,7,13,5};
    int2 Coord=(int2)Position.xy;
    uint Width, Height;
    VolumeCloudAlphaMaskTexture.GetDimensions(Width,Height);
    int2 Pixel=min((Coord>>1)+1,int2(Width,Height)-1);
    float4 Slice=VolumeCloudAlphaMaskTexture.Load(int3(Pixel,0));
    float3 Far=float3(Slice.yz,1);
    float3 Gap=Far-Slice.xyz;

    float Result=1.0;
    [branch] if(dot(Gap,Gap)>=.0001)
    {
        float Range=saturate(mad(-Position.w,1.0/30000.0,Slice.z)-.00001);
        float D=mad(Range*(Dither[(Coord.x&3)+4*(Coord.y&3)]-8),8.0,Position.w);
        float Z=D*(1.0/30000.0);
        float3 Active=(float3)(Z>=Slice.xyz)*(float3)(Z<Far);
        float Total=0;

        [loop] for(int I=-2;I<=2;I++)
        {
            float Depth=saturate(mad((float)I,.00025,Z));
            float3 Taps=mad(saturate((Depth-Slice.xyz)/Gap),.25,float3(0,.25,.5));
            Total+=Depth>Slice.z ? 1.0 : dot(Taps,Active);
        }

        float Fade=saturate(mad(D,1.0/30000.0,-Slice.y)*4000.0);
        Fade=min(Fade*Fade*mad(Fade,-2.0,3.0),1.0);
        Result=mad(-Fade*(Slice.w*Total),.2,1.0);
    }
    return Result;
}

float3 SurfaceNormal(Input V)
{
    float2 Step=mad(g_NormalMap.Sample(ModelSampler,V.UV.xy).xy,2.0,-1.0);
    float Z=sqrt(max(0,1-dot(Step,Step)));
    return normalize(mad(Z,V.Normal.xyz,mad(Step.x,V.Tangent.xyz,-Step.y*V.Bitangent.xyz)));
}

float4 Element(Input V,float SurfaceDepth,out float User)
{
    uint Index=V.Index;
    [branch] if(asfloat(g_InstanceParam[Index+5])!=0.0)
        if(g_BooleanMask.Load(int3(int2(V.Position.xy),0)).x<SurfaceDepth) discard;
    [branch] if(asuint(Params[5].z)!=0)
        if(g_Mask3.Sample(ModelSampler,V.UV.xy).z<asfloat(g_InstanceParam[Index+2])) discard;

    uint Instance=g_InstanceParam[Index];
    float3 Diffuse=g_AlbedoMap.Sample(ModelSampler,V.UV.xy).rgb*float3(Instance&255,(Instance>>8)&255,(Instance>>16)&255);
    float3 N=SurfaceNormal(V);
    float3 View=normalize(g_CameraVec.xyz-V.World.xyz);
    float2 Offset=float2(dot(View,V.Tangent.xyz),dot(View,V.Bitangent.xyz));
    float2 EmissionUV=mad(-Offset,Params[3].w,V.UV.zw);
    float2 Mask=g_Mask1.Sample(ModelSampler,V.UV.xy).ba;
    float2 NoiseUV=mad(V.UV.zw,Params[1].zw,Params[1].xy*g_CameraVec.w);
    float Noise=g_Mask1.Sample(ModelSampler,NoiseUV).r;
    float2 LightUV=mad(EmissionUV,Params[0].xy,Params[0].zw*g_CameraVec.w);
    float Detail=g_Mask1.Sample(ModelSampler,LightUV).g;
    float Density=saturate(mad(Noise,Params[4].y-Params[4].x,Params[4].x));
    float Alpha=Density*(Instance>>24)*Mask.y*(1.0/255.0);
    Alpha*=Cloud(V.Position);
    float Angle=1.0-saturate(N.z);
    float Power=Angle*Angle;
    Power=Power*Power;
    Power=exp2(log2(Angle*Power)*Params[2].w);
    float3 A=Hue(Params[2].xyz);
    float3 B=Hue(Params[3].xyz);
    float3 Tint=Color(mad(Power,B-A,A));
    float Flicker=1;

    [branch] if(asuint(Params[5].w)!=0)
    {
        float T=(asfloat(g_InstanceParam[Index+1])+g_CameraVec.w)*Params[4].w;
        Flicker=mad(mad(sin(T),.5,.5),Params[5].y-Params[5].x,Params[5].x);
    }

    uint Mode=g_InstanceParam[Index+3];
    User=Mode==1 ? g_CharacterParam.y : Mode==2 ? g_CharacterParam.z : Mode==3 ? g_CharacterParam.w : 1;
    float2 Scale=Scene[5].w>.5 ? Scene[7].zw : float2(1,1);
    float3 Glow=exp2(log2(abs(mad(Tint,Detail,1)))*Params[4].z)-1;
    Glow=Scale.x*(User*(Flicker*(Mask.x*Glow)));
    return float4(mad(Diffuse,1.0/255.0,Glow),Alpha*Scale.y);
}

bool IsTweyen()
{
    return Params[4].w == 2300.0 && Params[5].y == -2300.0 &&
           (Params[5].x == 4.0 || Params[5].x == 5.0) && all(asuint(Params[5].zw)==0);
}


#ifdef FABRIC_BRIDGE
// Same-batch HDR copy, taken before this fabric is drawn. Source alpha
// and depth are shared with the unmodified standalone program.
Texture2D<float3> g_LitBacking : register(t30);

// Opaque character visibility, zero if absent. This sample gates only
// direct illumination. It must never change coverage or transmission.
Texture2D<float> g_Visibility : register(t31);

static float FabricTransmission=1;

// Estimate confidence in a lit, warm substrate. Never apply inverse skin
// reflectance to a bright blue weapon, open sky or unlit clear pixels.
float BackingWeight(float3 C)
{
    float H=max(C.r,.00001);
    float Sky=max(.00001,Scene[1].w);
    float Range=smoothstep(.59*Sky,1.31*Sky,H);
    float2 Relative=C.gb/H;
    return Range*(1-smoothstep(.465,.595,Relative.x))*(1-smoothstep(.55,.82,Relative.y))*
           smoothstep(.13,.265,Relative.x)*smoothstep(.065,.15,Relative.y);
}

float3 LitFabric(Input V,float3 Tint,float4 Map,float User,bool Black,float Alpha,float NdotL,float2 Extent)
{
    int2 Pixel=int2(V.Position.xy);
    float3 Base=max(0,g_LitBacking.Load(int3(Pixel,0)));
    // Element interpolates the normal in view space. Do not dot it
    // against a world-space camera ray when the camera turns.
    float3 ClothNormal=normalize(V.Normal.xyz);
    float Rim=1-saturate(abs(ClothNormal.z));
    float3 Thread=Map.rgb/(Black ? float3(.15,.098,.117) : float3(.753,.738,.753));
    float3 Skin=float3(.965,.468,.352);
    // Reject dissimilar neighbours before estimating local illumination.
    // Radius follows projected size. Sampling never crosses the viewport.
    float Radius=clamp(.009*Extent.y/max(.5,V.Extra6.w),1,31);
    float W=BackingWeight(Base);
    float Weight=W*6;
    float Sun=Weight*saturate(g_Visibility.Load(int3(Pixel,0)));
    float3 Sum=Base*Weight;
    static const float2 Offsets[] = {
        float2(1,0),float2(-1,0),float2(0,1),float2(0,-1),
        float2(.36,.36),float2(-.36,.36),float2(.36,-.36),float2(-.36,-.36)
    };
    [unroll] for(int I=0;I<8;I++)
    {
        int2 P=clamp(Pixel+int2(round(Offsets[I]*Radius)),0,int2(Extent)-1);
        float3 C=max(0,g_LitBacking.Load(int3(P,0)));
        float S=BackingWeight(C)*(1-W*smoothstep(.085,.38,length(Base-C)/max(.001,Base.r+C.r)));
        Sun+=S*saturate(g_Visibility.Load(int3(P,0)));
        Weight+=S;
        Sum+=C*S;
    }

    // On loose sleeves and hems the first visible surface behind the cloth
    // can be a distant wall. Extend the nearby incident field across the
    // gap, guided by the smooth projected normal of the garment.
    float2 Slope=ClothNormal.xy*float2(1,-1)*sign(ClothNormal.z);
    float2 Inward=-Slope*rsqrt(max(1e-12,dot(Slope,Slope)));
    float2 Across=float2(Inward.y,-Inward.x);
    float Sky=max(.00001,Scene[1].w);
    float3 Fallback=Sky;
    [branch] if(Weight<6)
    {
        float3 NearSum=0;
        float NearWeight=0;
        static const float2 Guides[] = {
            float2(1.2,0),float2(2.4,0),float2(3.8,.65),float2(3.8,-.65),
            float2(5.2,0)
        };
        [unroll] for(int J=0;J<5;J++)
        {
            float2 Offset=Guides[J].x*Inward+Guides[J].y*Across;
            int2 P=clamp(Pixel+int2(round(Offset*Radius)),0,int2(Extent)-1);
            float3 C=max(0,g_LitBacking.Load(int3(P,0)));
            float S=BackingWeight(C);
            NearWeight+=S;
            NearSum+=S*C;
        }

        Fallback=lerp(Sky*1.65,NearSum/max(.0001,NearWeight)/Skin,smoothstep(0,1.8,NearWeight));
    }

    float3 Mean=Sum/max(Weight,.0001);
    float3 Ambient=lerp(Fallback,Mean/Skin,smoothstep(.10,6,Weight));
    float L=max(.0001,dot(Ambient,float3(.2126,.7152,.0722)));

    // Reflection is attached to the garment. Only the hardware blend
    // carries the actual colour behind it, once for each visible layer.
    // Retain the light's hue and soften tints from the substrate.
    float3 Key=max(0,Scene[0].xyz*Scene[0].w)*.318309886;
    float Visibility=Sun/max(.0001,Weight)*smoothstep(.05,6,Weight);
    float3 Light=lerp(L,Ambient,.82);
    if (Black)
        Light*=sqrt(Sky/L);
    else
    {
        // The backing already includes the key. Bound the additional
        // directional response by the local field. Roll off very bright
        // reflections relative to sky, before the game applies bloom.
        float3 Bounce=lerp(L,Ambient,.36)*lerp(.51,1.09,L/(L+Sky));
        float3 Direct=Key*Visibility*(.20+.38*NdotL);
        float3 Room=Bounce*1.40;
        float Exposure=.255*L/Sky;
        Light=(Bounce+Room*Direct/max(.0001,Room+Direct))*rsqrt(1+Exposure*Exposure);
    }
    float3 Fiber=Tint*max(0,User);
    float Wrap=1+.31*(NdotL-.48);

    // Increased optical path at grazing angles. Scatter the additional
    // intercepted light back from pale fibres rather than tinting the skin.
    float Path=Rim*(1.63-.63*Rim);
    float Optical=Black ? 1.04 : 1.46;
    FabricTransmission=pow(max(.0001,1-Alpha),Path*Optical);
    float Scatter=(1-FabricTransmission)*(1-Alpha)/max(.0001,Alpha);

    if(Black)
    {
        float Glint=4*Rim*(1-Rim);
        float3 Carbon=float3(.022,.028,.035)*(Wrap+.48*Scatter);
        float3 Silk=float3(.038,.055,.070)*Glint*(.32+.78*NdotL);
        return Light*Fiber*sqrt(max(0,Thread))*(Carbon+Silk);
    }

    float3 Yarn=sqrt(max(0,Thread))*float3(1.76,2.14,2.45);
    float Open=saturate(1-Path);
    float Forward=Open*Open*(.07+.07*NdotL);
    return Light*Fiber*Yarn*((1+.22*NdotL)*(1-Forward)+Scatter*.87);
}

#else
// The Element pass has no local shadow or IBL textures. Assume the shadowed
// part of the key and let the existing translucent blend carry local changes.
float3 FabricLight(Input V,float3 Albedo,float3 InstanceColor,float NdotL,float User)
{
    float3 Key=max(0,Scene[0].xyz*Scene[0].w);
    float Peak=max(Key.x,max(Key.y,Key.z));
    float3 Shade=max(0,Scene[20].xyz);
    if(!any(Shade)) Shade=1;
    float3 Direct=Key*((248.0/255.0)*NdotL*saturate(Scene[2].w));
    float3 DiffuseIBL=Shade*max(0,Scene[1].w)*(.8*Peak/(.5+Peak));
    return InstanceColor*Albedo*max(0,User)*.318309886*(Direct+DiffuseIBL);
}
#endif

float4 Cloth(Input V,float4 Native,float User)
{
    bool Black=Params[5].x==4;
    float4 Map=g_AlbedoMap.Sample(ModelSampler,V.UV.xy);
    float A=saturate(Map.a);
    float Density=1+(Black ? 2.06 : 1.06)*(1-A)*(1-A);
    float3 N=SurfaceNormal(V);
    float NdotL=saturate(dot(N,Scene[1].xyz));
    float Edge=1-saturate(abs(N.z));
    Edge*=Edge;

    // White and black use the two native tint vectors as relative reflectance controls.
    float3 C1=Params[2].xyz/(Black ? float3(.01,.009,.008) : float3(2.15,2.48,2.68));
    float3 C2=Params[3].xyz/(Black ? float3(.01,.009,.008) : float3(.94,1.09,1.18));
    float3 Tint=lerp(C1,C2,Edge);
#ifndef FABRIC_BRIDGE
    float3 BlackFiber=float3(.20,.31,.375);
    float3 Fiber=Map.rgb*(Black ? BlackFiber : float3(.58,.99,1.19));
#endif
    uint Instance=g_InstanceParam[V.Index];
    float3 InstanceColor=float3(Instance&255,(Instance>>8)&255,(Instance>>16)&255)*(1.0/255.0);
#ifndef FABRIC_BRIDGE
    float3 Result=FabricLight(V,Tint*Fiber,InstanceColor,NdotL,User);
    // Keep silhouettes translucent and attenuate grazing reflections.
    Result*=1-(Black ? .48 : .28)*Edge;
#endif
    // The paired shoulder normals carry the turn. Keep the fabric coverage
    // continuous across UV islands, including instance fades and cloud occlusion.
    float Alpha=Native.a*Density;
#ifdef FABRIC_BRIDGE
    uint W,H;
    g_LitBacking.GetDimensions(W,H);
    if(!W || !H) return float4(Native.rgb,Alpha);
    float3 Result=LitFabric(V,Tint*InstanceColor,Map,User,Black,saturate(Alpha),NdotL,float2(W,H));
#endif
    return float4(Result,Alpha);
}

float4 Shade(Input V,float SurfaceDepth)
{
    float User;
    float4 Native=Element(V,SurfaceDepth,User);
    [branch] if(IsTweyen()) Native=Cloth(V,Native,User);
    return Native;
}

// Shoulder seam depth correction only for the tagged cloth.
// Native ps_character_outline_metal derives view depth from
// W = cb0[6].w / (SV_Position.z + cb0[6].z).
// The b13 range supplies a fallback only if the relation is reproduced.
// Thickness is line-of-sight distance in world units, e.g. 0.002 for 2 mm
// when the model-to-world transform is unit scale. Do not enlarge globally.
cbuffer SceneBuffer : register(b0) { float4 ViewProjectionRows[8]; }

float ClothDepth(Input V,float Coverage,float Thickness)
{
    float Z=V.Position.z;
    if(!IsTweyen() || !(Coverage>0 && Thickness>0)) return Z;
    float W=V.Extra6.w;
    if(!(W>0 && Z>0 && Z<1)) return Z;
    float2 P=ViewProjectionRows[6].zw;
    bool Projected=(P.x<=-0.99999 && P.y<0 && abs(P.y/W-P.x-Z)<.000005);
    if(!Projected)
    {
        float Near=g_CameraParam.x, Span=g_CameraParam.y;
        if(!(Near>0 && Span>Near && Near<W && W<Near+Span)) return Z;
        P.x=-(1+Near/Span);
        P.y=P.x*Near;
        if(!(abs(P.y/W-P.x-Z)<.000005)) return Z;
    }
    float D=max(W,length(g_CameraVec.xyz-V.World.xyz));
    float Shift=min(saturate(Coverage)*Thickness*W/D,.02*W);
    float Delta=P.y*Shift/(W*(W-Shift));
    return min(Z,saturate(Z+Delta));
}

float Patch(float2 UV,float4 Box)
{
    float2 Gap=min(UV-Box.xy,Box.zw-UV);
    return smoothstep(0.0,.003,min(Gap.x,Gap.y));
}

float ShoulderMask(float2 UV)
{
    float A=Patch(UV,float4(.248,.197,.284,.245));
    A=max(A,Patch(UV,float4(.422,.198,.461,.247)));
    A=max(A,Patch(UV,float4(.494,.633,.513,.661)));
    A=max(A,Patch(UV,float4(.728,.628,.749,.644)));
    A=max(A,Patch(UV,float4(.746,.606,.768,.644)));
    A=max(A,Patch(UV,float4(.960,.597,1.003,.647)));
    return A;
}

struct ColorDepth
{
    float4 Color : SV_Target0;
#ifdef FABRIC_BRIDGE
    float4 Transmission : SV_Target1;
#endif
    float Depth : SV_DepthLessEqual;
};
ColorDepth Main(Input V)
{
    ColorDepth O;
    float Shoulder=ShoulderMask(V.UV.xy);
    O.Depth=ClothDepth(V,Shoulder,.0085);
    O.Color=Shade(V,O.Depth);
#ifdef FABRIC_BRIDGE
    O.Transmission=float4((1-O.Color.a)*FabricTransmission.xxx,1-O.Color.a);
#endif
    return O;
}
