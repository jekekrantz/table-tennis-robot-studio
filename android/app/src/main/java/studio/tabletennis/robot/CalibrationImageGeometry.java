package studio.tabletennis.robot;

/** Camera2 corner coordinates to OpenCV pixel centres, before lens rectification. */
final class CalibrationImageGeometry {
    private CalibrationImageGeometry() { }

    static double[] intrinsics(double[] sensor, double[] crop, int width, int height) {
        if(sensor.length!=5 || crop.length!=4 || width<=0 || height<=0)
            throw new IllegalArgumentException("Invalid calibration dimensions.");
        for(double v:sensor)if(!Double.isFinite(v))throw new IllegalArgumentException("Invalid intrinsics.");
        for(double v:crop)if(!Double.isFinite(v))throw new IllegalArgumentException("Invalid crop.");
        double left=crop[0],top=crop[1],sw=crop[2]-left,sh=crop[3]-top;
        if(!(sw>0&&sh>0&&sensor[0]>0&&sensor[1]>0)||Math.abs(sensor[4])>1e-6)
            throw new IllegalArgumentException("Unsupported Camera2 intrinsics/crop/skew.");
        double aspect=(double)width/height;
        if(sw/sh>aspect){double value=sh*aspect;left+=(sw-value)/2;sw=value;}
        else{double value=sw/aspect;top+=(sh-value)/2;sh=value;}
        double sx=width/sw,sy=height/sh;
        return new double[]{sensor[0]*sx,sensor[1]*sy,(sensor[2]-left)*sx-.5,(sensor[3]-top)*sy-.5};
    }
}
