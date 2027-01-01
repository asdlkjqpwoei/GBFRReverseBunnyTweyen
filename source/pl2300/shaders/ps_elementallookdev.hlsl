// Register layout and blend behaviour of the local Element material pass.
cbuffer ParamBuffer : register(b4) { float4 Params[7]; }
cbuffer CutCharacterMaterialDataBuf : register(b6) { float4 Scene[21]; }
cbuffer CharacterShaderParam : register(b7) { float4 g_CharacterParam; }
cbuffer CamParam_HPixel_Buffer : register(b13) { float4 g_CameraParam; float4 g_CameraVec; float4 g_CameraParam2; }
Texture2D<float4> g_AlbedoMap : register(t0);
Texture2D<float4> g_NormalMap : register(t1);
Texture2D<float4> g_ShadowTexture : register(t3);
Texture2D<float4> g_Mask1 : register(t5);
Texture2D<float4> g_Mask3 : register(t6);
Texture2D<float4> VolumeCloudAlphaMaskTexture : register(t7);
Texture2D<float4> g_BooleanMask : register(t8);
StructuredBuffer<uint> g_InstanceParam : register(t27);
SamplerState ModelSampler : register(s0);
#define Shadow g_ShadowTexture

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

float4 Element(Input V,float SurfaceDepth)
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
    float User=Mode==1 ? g_CharacterParam.y : Mode==2 ? g_CharacterParam.z : Mode==3 ? g_CharacterParam.w : 1;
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


// Only the tagged material needs the target size. If not supplied by this pass,
// use the native Element VS's unmodified current-frame clip position.
cbuffer HPixel_Buffer : register(b12) { float4 g_TargetUvParam; }

float ScreenShadow(Input V)
{
    uint W,H;
    Shadow.GetDimensions(W,H);
    if(W==0 || H==0) return 1;
    float2 UV=V.Extra6.xy/max(V.Extra6.w,.00001)*float2(.5,-.5)+.5;
    if(all(g_TargetUvParam.zw>1)) UV=V.Position.xy/g_TargetUvParam.zw;
    float2 HalfTexel=.5/float2(W,H);
    // A compact footprint softens hard screen-shadow transitions across a thin surface.
    float2 Radius=HalfTexel*4;
    float Value=Shadow.SampleLevel(ModelSampler,clamp(UV,HalfTexel,1-HalfTexel),0).r*.40;
    [unroll] for(int i=0;i<4;i++)
    {
        float2 U=UV+Radius*float2((i&1)?1:-1,(i&2)?1:-1);
        Value+=Shadow.SampleLevel(ModelSampler,clamp(U,HalfTexel,1-HalfTexel),0).r*.15;
    }
    return saturate(max(Value,Scene[2].w));
}

float Photopic(float3 RGB)
{
    return dot(RGB,float3(.2126,.7152,.0722));
}

// Local fabric density follows the two rear armholes. Each ellipse is mapped
// separately for UV islands; the mask does not depend on pixel coordinates.
float ArmholeFalloff(float2 P,float2 Center,float2 U,float2 V)
{
    float2 D=P-Center;
    float2 Q=D.x*U+D.y*V;
    return 1.0-smoothstep(.24,1.0,dot(Q,Q));
}

float ArmholeDensity(float2 UV)
{
    float2 P=UV*1000.0;
    float R=ArmholeFalloff(P,float2(454.8774,227.5463),float2(-.09769,.01868),float2(-.00712,.05551));
    R=max(R,ArmholeFalloff(P,float2(499.7363,642.6582),float2(-.12182,.04695),float2(.08257,.01851)));
    if(UV.x<.7475)
        R=max(R,ArmholeFalloff(P,float2(746.5121,639.9744),float2(-.05406,.04645),float2(.13181,-.00344)));
    float Y=(P.y-215.0)/5.2;
    float T=saturate(1-Y*Y);
    float Boundary=259.0+.55*max(0,226.0-P.y)+2.3*T*T;
    float L=ArmholeFalloff(P,float2(269.9,219.4),float2(.077,0),float2(.035,.038));
    L*=smoothstep(-.2,2.4,P.x-Boundary);
    return max(.39*R,.365*L);
}

float4 Cloth(Input V,float4 Native)
{
    bool Black=Params[5].x==4;
    float4 Map=g_AlbedoMap.Sample(ModelSampler,V.UV.xy);
    float A=saturate(Map.a);
    float Density=1+(Black ? 2.06 : 1.06)*(1-A)*(1-A);
    float3 N=SurfaceNormal(V);
    float3 L=Scene[1].xyz;
    L*=rsqrt(max(dot(L,L),.0001));
    float Nl=dot(N,L);
    float Facing=saturate(abs(N.z));
    float Edge=(1-Facing)*(1-Facing);
    float NdotL=saturate((Nl+.20)/1.20);
    float Diffuse=NdotL+.16*saturate(-Nl);
    float3 H=L+float3(0,0,1);
    H*=rsqrt(max(dot(H,H),.0001));
    float SmoothSpec=pow(saturate(dot(N,H)),12.0)*NdotL;
    float ClothSpec=(.08+.92*Edge)*saturate(.52+.48*Nl);
    float Shadowing=ScreenShadow(V);

    // White and black use the two native tint vectors as relative reflectance controls.
    float3 C1=Params[2].xyz/(Black ? float3(.01,.009,.008) : float3(2.15,2.48,2.68));
    float3 C2=Params[3].xyz/(Black ? float3(.01,.009,.008) : float3(.94,1.09,1.18));
    float3 Tint=lerp(C1,C2,Edge);
    float3 Fiber=Photopic(Map.rgb)*(Black ? float3(.320,.497,.789) : float3(1.055,1.26,1.49));
    float3 Gloss=Black ? float3(.037,.044,.051) : float3(.102,.124,.158);
    float3 Incident=max(0,Scene[0].xyz*Scene[0].w)*(.318309886*lerp(Black ? .57 : .36,1,Shadowing));
    Incident=lerp(Photopic(Incident).xxx,Incident,.44);
    float3 Direct=(Black ? 1.51 : 1.32)*Incident/(1+Photopic(Incident)*.105);
    float Sky=max(0,Scene[2].z);
    if(Sky<=0) Sky=max(0,Scene[1].w);
    float Bounce=Photopic(max(0,Scene[0].xyz*Scene[0].w));
    float3 AmbientLight=float3(1.08,1.16,1.29)*(Sky/(1+.19*Sky)+(Black ? .197 : .221)*Bounce/(1+.075*Bounce));
    float3 Irradiance=AmbientLight+Diffuse*Direct;
    float3 Reflections=Gloss*((.48*SmoothSpec+ClothSpec)*Direct+.48*Edge*AmbientLight);
    uint Instance=g_InstanceParam[V.Index];
    float3 InstanceColor=float3(Instance&255,(Instance>>8)&255,(Instance>>16)&255)*(1.0/255.0);
    float3 Result=InstanceColor*Tint*(Fiber*Irradiance+Reflections);
    // Keep silhouettes translucent and attenuate grazing reflections.
    Result*=1-(Black ? .48 : .28)*Edge;
    // Keep instance fades, cloud occlusion and fully clear pixels intact.
    float Sewing=ArmholeDensity(V.UV.xy)*(Black ? 1.0 : .26);
    float Extra=saturate(1-A*Density)*Sewing;
    return float4(Result,Native.a*(Density+Extra/max(A,.18)));
}

float4 Shade(Input V,float SurfaceDepth)
{
    float4 Native=Element(V,SurfaceDepth);
    [branch] if(IsTweyen()) Native=Cloth(V,Native);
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

struct ColorDepth { float4 Color : SV_Target0; float Depth : SV_DepthLessEqual; };
ColorDepth Main(Input V)
{
    ColorDepth O;
    float Shoulder=ShoulderMask(V.UV.xy);
    O.Depth=ClothDepth(V,Shoulder,.0085);
    O.Color=Shade(V,O.Depth);
    return O;
}
