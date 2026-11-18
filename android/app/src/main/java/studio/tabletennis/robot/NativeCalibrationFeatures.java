package studio.tabletennis.robot;

import android.app.Activity;
import android.webkit.WebView;
import java.io.*;
import java.nio.*;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.*;
import org.opencv.android.OpenCVLoader;
import org.opencv.core.*;
import org.opencv.imgcodecs.Imgcodecs;
import org.opencv.imgproc.Imgproc;

/** Original Python feature-map preparation, using the same OpenCV operations. */
final class NativeCalibrationFeatures {
    private final Activity activity;private final WebView web;private final NativeCameraManager camera;
    private final AtomicBoolean busy=new AtomicBoolean();
    NativeCalibrationFeatures(Activity a,WebView w,NativeCameraManager c){activity=a;web=w;camera=c;}
    void prepare(String id,String sourceName,int targetWidth){
        if(!busy.compareAndSet(false,true)){emit(id,null,"Feature preparation already running");return;}
        new Thread(()->{
            ArrayList<Mat> allocated=new ArrayList<>();JSONObject response=null;String failure=null;
            try{
                if(!OpenCVLoader.initLocal())throw new IOException("OpenCV unavailable");
                File source=camera.mediaFile(sourceName);if(source==null)throw new IOException("Rectified calibration source missing");
                Mat image=Imgcodecs.imread(source.getAbsolutePath(),Imgcodecs.IMREAD_COLOR|Imgcodecs.IMREAD_IGNORE_ORIENTATION);allocated.add(image);
                if(image.empty())throw new IOException("Calibration source cannot be decoded");
                int originalWidth=image.cols();double scale=Math.min(1.,(double)targetWidth/originalWidth);
                Mat resized=mat(allocated);Imgproc.resize(image,resized,new Size(),scale,scale,Imgproc.INTER_AREA);image.release();
                int width=resized.cols(),height=resized.rows();
                Mat gray8=mat(allocated),gray=mat(allocated),local=mat(allocated),normalized=mat(allocated),gx=mat(allocated),gy=mat(allocated),gradient=mat(allocated),lab=mat(allocated);
                Imgproc.cvtColor(resized,gray8,Imgproc.COLOR_BGR2GRAY);gray8.convertTo(gray,CvType.CV_32F);
                Imgproc.GaussianBlur(gray,local,new Size(0,0),17);Core.subtract(gray,local,normalized);
                Imgproc.Scharr(gray,gx,CvType.CV_32F,1,0);Imgproc.Scharr(gray,gy,CvType.CV_32F,0,1);Core.magnitude(gx,gy,gradient);
                float[] order=new float[width*height];gradient.get(0,0,order);Arrays.sort(order);double rank=(order.length-1)*.96;int lo=(int)Math.floor(rank);double robust=order[lo]+(order[Math.min(lo+1,order.length-1)]-order[lo])*(rank-lo);if(robust==0)robust=1;order=null;
                Core.divide(gx,new Scalar(robust),gx);Core.divide(gy,new Scalar(robust),gy);Core.divide(gradient,new Scalar(robust),gradient);Core.min(gradient,new Scalar(2),gradient);
                Imgproc.cvtColor(resized,lab,Imgproc.COLOR_BGR2Lab);resized.release();
                int y0=(int)(.46*height),y1=(int)(.88*height),x0=(int)(.10*width),x1=(int)(.90*width);ArrayList<float[]> candidates=new ArrayList<>();
                byte[] labRow=new byte[width*3];float[] gradientRow=new float[width];
                for(int pass=0;pass<2;pass++){
                    candidates.clear();for(int y=y0;y<y1;y++){lab.get(y,0,labRow);gradient.get(y,0,gradientRow);for(int x=x0;x<x1;x++)if(pass==1||gradientRow[x]<.24)candidates.add(new float[]{labRow[3*x]&255,labRow[3*x+1]&255,labRow[3*x+2]&255});}
                    if(candidates.size()>=500)break;
                }
                int stride=Math.max(1,candidates.size()/18000),count=(candidates.size()+stride-1)/stride;
                if(count<5)throw new IOException("Insufficient surface samples");
                Mat samples=new Mat(count,3,CvType.CV_32F);allocated.add(samples);float[] data=new float[count*3];for(int i=0;i<count;i++)System.arraycopy(candidates.get(i*stride),0,data,i*3,3);samples.put(0,0,data);candidates.clear();
                Mat labels=mat(allocated),centers=mat(allocated);Core.setRNGSeed(1249);Core.kmeans(samples,5,labels,new TermCriteria(TermCriteria.EPS+TermCriteria.MAX_ITER,35,.2),4,Core.KMEANS_PP_CENTERS,centers);
                int[] labelValues=new int[count],counts=new int[5];labels.get(0,0,labelValues);for(int label:labelValues)counts[label]++;
                ArrayList<Integer> eligible=new ArrayList<>();for(int i=0;i<5;i++){double light=centers.get(i,0)[0];if(counts[i]>=Math.max(60,.07*count)&&light>=28&&light<=190)eligible.add(i);}
                if(eligible.isEmpty()){int largest=0;for(int i=1;i<5;i++)if(counts[i]>counts[largest])largest=i;eligible.add(largest);}
                eligible.sort((a,b)->Integer.compare(counts[a],counts[b]));if(eligible.size()>3)eligible=new ArrayList<>(eligible.subList(eligible.size()-3,eligible.size()));
                ArrayList<double[]> colors=new ArrayList<>();for(int i:eligible)colors.add(new double[]{centers.get(i,0)[0],centers.get(i,1)[0],centers.get(i,2)[0]});
                Mat probability=new Mat(height,width,CvType.CV_32F);allocated.add(probability);float[] probRow=new float[width];
                for(int y=0;y<height;y++){lab.get(y,0,labRow);for(int x=0;x<width;x++){double best=0;for(double[] color:colors){double d=0;for(int k=0;k<3;k++){double v=(labRow[3*x+k]&255)-color[k];d+=v*v;}best=Math.max(best,Math.exp(-.5*d/(27*27)));}probRow[x]=(float)best;}probability.put(y,0,probRow);}
                Mat texture=mat(allocated),clear=mat(allocated),textureMask=mat(allocated),surface=mat(allocated),openKernel=Imgproc.getStructuringElement(Imgproc.MORPH_RECT,new Size(5,5)),erodeKernel=Imgproc.getStructuringElement(Imgproc.MORPH_RECT,new Size(9,9));allocated.add(openKernel);allocated.add(erodeKernel);
                Imgproc.GaussianBlur(gradient,texture,new Size(0,0),3);Core.compare(probability,new Scalar(.30),clear,Core.CMP_GT);Core.compare(texture,new Scalar(.44),textureMask,Core.CMP_LT);Core.bitwise_and(clear,textureMask,clear);Imgproc.morphologyEx(clear,clear,Imgproc.MORPH_OPEN,openKernel);Imgproc.erode(clear,surface,erodeKernel);surface.convertTo(surface,CvType.CV_32F,1./255);
                String name="features-"+id.replaceAll("[^A-Za-z0-9._-]","_")+".f32";File file=new File(activity.getFilesDir(),"developer-captures/"+name);
                try(OutputStream stream=new BufferedOutputStream(new FileOutputStream(file))){ByteBuffer bytes=ByteBuffer.allocate(width*4).order(ByteOrder.LITTLE_ENDIAN);float[] row=new float[width];for(Mat array:new Mat[]{normalized,gx,gy,probability,surface})for(int y=0;y<height;y++){array.get(y,0,row);bytes.clear();for(float value:row)bytes.putFloat(value);stream.write(bytes.array());}}
                response=new JSONObject().put("width",width).put("height",height).put("scale",scale).put("sourceName",name).put("url","https://appassets.androidplatform.net/native-media/"+name);
            }catch(Exception error){failure=error.toString();}finally{for(Mat m:allocated)m.release();busy.set(false);}emit(id,response,failure);
        },"PrototypeCalibrationFeatures").start();
    }
    private Mat mat(ArrayList<Mat> allocated){Mat value=new Mat();allocated.add(value);return value;}
    private void emit(String id,JSONObject response,String error){try{JSONObject d=response==null?new JSONObject():response;d.put("requestId",id).put("type",error==null?"calibration-features-ready":"error");if(error!=null)d.put("message",error);String js="window.__nativeCameraEvent&&window.__nativeCameraEvent("+JSONObject.quote(d.toString())+")";activity.runOnUiThread(()->web.evaluateJavascript(js,null));}catch(JSONException ignored){}}
}
