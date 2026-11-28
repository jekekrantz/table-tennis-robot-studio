package studio.tabletennis.robot;

public final class CalibrationImageGeometrySelfTest {
    private static void near(double actual,double expected){
        if(Math.abs(actual-expected)>1e-8)throw new AssertionError(actual+" != "+expected);
    }
    public static void main(String[] args){
        double[] k=CalibrationImageGeometry.intrinsics(new double[]{2906.25,2906.25,2000,1500,0},new double[]{0,0,4000,3000},3840,2160);
        near(k[0],2790);near(k[1],2790);near(k[2],1919.5);near(k[3],1079.5);
        k=CalibrationImageGeometry.intrinsics(new double[]{800,810,900,700,0},new double[]{100,100,1700,1300},800,600);
        near(k[0],400);near(k[1],405);near(k[2],399.5);near(k[3],299.5);
        boolean rejected=false;
        try{CalibrationImageGeometry.intrinsics(new double[]{800,810,900,700,2},new double[]{0,0,1600,1200},800,600);}
        catch(IllegalArgumentException expected){rejected=true;}
        if(!rejected)throw new AssertionError("Skew must not be silently discarded");
        System.out.println("Calibration image geometry self-test: PASS");
    }
}
