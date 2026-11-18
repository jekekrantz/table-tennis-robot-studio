package studio.tabletennis.robot;

import android.app.Activity;
import android.webkit.WebView;
import java.io.File;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONArray;
import org.json.JSONObject;
import org.opencv.android.OpenCVLoader;
import org.opencv.core.*;
import org.opencv.imgcodecs.Imgcodecs;
import org.opencv.imgproc.Imgproc;
import org.opencv.imgproc.LineSegmentDetector;
import org.opencv.calib3d.Calib3d;

/** JPEG rectification and LSD only; the shared JS runtime owns RANSAC. */
final class NativeCalibrationLines {
    private final Activity activity;
    private final WebView webView;
    private final NativeCameraManager camera;
    private final AtomicBoolean busy = new AtomicBoolean();
    NativeCalibrationLines(Activity activity, WebView webView, NativeCameraManager camera) {
        this.activity=activity; this.webView=webView; this.camera=camera;
    }
    void detect(String requestId,String sourceName,String modelJson) {
        if (!busy.compareAndSet(false,true)) { emit(requestId,null,"Line detection is already running."); return; }
        new Thread(() -> {
            try { if (!OpenCVLoader.initLocal()) throw new IllegalStateException("Could not load OpenCV."); }
            catch(Throwable error) { busy.set(false);emit(requestId,null,error.toString());return; }
            Mat image=new Mat(), k=new Mat(3,3,CvType.CV_64F), distortion=new Mat(1,5,CvType.CV_64F);
            Mat rectified=new Mat(), small=new Mat(), gray=new Mat(), lines=new Mat();
            LineSegmentDetector detector=null;
            JSONObject response=null;String failure=null;
            try {
                File source=camera.mediaFile(sourceName);
                if (source==null) throw new IllegalArgumentException("Calibration JPEG is unavailable.");
                JSONObject model=new JSONObject(modelJson);
                image.release();image=Imgcodecs.imread(source.getAbsolutePath(),Imgcodecs.IMREAD_COLOR|Imgcodecs.IMREAD_IGNORE_ORIENTATION);
                if (image.empty()) throw new IllegalArgumentException("Could not decode calibration JPEG.");
                JSONArray intrinsic=model.getJSONArray("intrinsicCalibration"), crop=model.getJSONArray("cropRegion");
                double[] sensor=new double[intrinsic.length()],bounds=new double[crop.length()];
                for(int i=0;i<sensor.length;i++)sensor[i]=intrinsic.getDouble(i);
                for(int i=0;i<bounds.length;i++)bounds[i]=crop.getDouble(i);
                double[] mapped=CalibrationImageGeometry.intrinsics(sensor,bounds,image.cols(),image.rows());
                double fx=mapped[0],fy=mapped[1],cx=mapped[2],cy=mapped[3];
                k.put(0,0,new double[]{fx,0,cx,0,fy,cy,0,0,1});
                double[] coefficients=new double[5]; JSONArray raw=model.optJSONArray("distortion");
                if (raw!=null && raw.length()==5) {
                    coefficients=new double[]{raw.getDouble(0),raw.getDouble(1),raw.getDouble(3),raw.getDouble(4),raw.getDouble(2)};
                }
                distortion.put(0,0,coefficients);
                Calib3d.undistort(image,rectified,k,distortion);
                double scale=Math.min(1.,1280./rectified.cols());
                Imgproc.resize(rectified,small,new Size(Math.round(rectified.cols()*scale),Math.round(rectified.rows()*scale)),0,0,Imgproc.INTER_AREA);
                Imgproc.cvtColor(small,gray,Imgproc.COLOR_BGR2GRAY);
                detector=Imgproc.createLineSegmentDetector(Imgproc.LSD_REFINE_STD);detector.detect(gray,lines);
                JSONArray detected=new JSONArray();
                for (int i=0;i<lines.rows();i++) {
                    double[] line=lines.get(i,0); if(line==null || line.length<4) continue;
                    double dx=line[2]-line[0],dy=line[3]-line[1],length=Math.hypot(dx,dy);
                    if(length<35) continue;
                    double x=(line[0]+line[2])/2,y=(line[1]+line[3])/2;
                    int ax=(int)Math.max(0,Math.min(gray.cols()-1,Math.round(x-2*dy/length)));
                    int ay=(int)Math.max(0,Math.min(gray.rows()-1,Math.round(y+2*dx/length)));
                    int bx=(int)Math.max(0,Math.min(gray.cols()-1,Math.round(x+2*dy/length)));
                    int by=(int)Math.max(0,Math.min(gray.rows()-1,Math.round(y-2*dx/length)));
                    double contrast=Math.abs(gray.get(ay,ax)[0]-gray.get(by,bx)[0]);
                    JSONArray item=new JSONArray();for(double value:line)item.put(value);item.put(contrast);detected.put(item);
                }
                String outputName="rectified-"+requestId.replaceAll("[^A-Za-z0-9._-]","_")+".png";
                File output=new File(activity.getFilesDir(),"developer-captures/"+outputName);
                if(!Imgcodecs.imwrite(output.getAbsolutePath(),rectified)) throw new IllegalStateException("Could not save rectified calibration image.");
                JSONObject result=new JSONObject();result.put("lines",detected);result.put("width",small.cols());result.put("height",small.rows());
                result.put("sourceName",outputName);result.put("sourceWidth",image.cols());result.put("sourceHeight",image.rows());
                result.put("url","https://appassets.androidplatform.net/native-media/"+outputName);
                result.put("camera",new JSONObject().put("fx",fx).put("fy",fy).put("cx",cx).put("cy",cy)
                    .put("referenceWidth",image.cols()).put("referenceHeight",image.rows()).put("distortion",new JSONArray(coefficients)));
                response=result;
            } catch(Exception error) { failure=error.toString(); }
            finally { if(detector!=null)detector.clear(); image.release();k.release();distortion.release();rectified.release();small.release();gray.release();lines.release();busy.set(false); }
            emit(requestId,response,failure);
        },"CalibrationLineDetection").start();
    }
    private void emit(String requestId,JSONObject result,String error) {
        try {
            JSONObject detail=result==null?new JSONObject():result;
            detail.put("requestId",requestId);detail.put("type",error==null?"calibration-lines-ready":"error");
            if(error!=null)detail.put("message",error);
            String script="window.__nativeCameraEvent&&window.__nativeCameraEvent("+JSONObject.quote(detail.toString())+")";
            activity.runOnUiThread(() -> webView.evaluateJavascript(script,null));
        } catch(Exception ignored) { }
    }
}
