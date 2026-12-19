package app.mutsumi.community;

import android.content.*;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.*;

public final class PhotoCapture extends ContentProvider {
    public boolean onCreate(){return true;}
    private File file(Uri u) throws FileNotFoundException {
        if(!"/capture.jpg".equals(u.getPath()))throw new FileNotFoundException();
        return new File(getContext().getCacheDir(),"capture.jpg");
    }
    public ParcelFileDescriptor openFile(Uri u,String mode)throws FileNotFoundException{
        return ParcelFileDescriptor.open(file(u),ParcelFileDescriptor.parseMode(mode));
    }
    public Cursor query(Uri u,String[] fields,String sel,String[] args,String sort){
        try{File f=file(u);String[] cols=fields!=null?fields:new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE};
            MatrixCursor c=new MatrixCursor(cols);Object[] row=new Object[cols.length];for(int i=0;i<cols.length;i++){
                if(cols[i].equals(OpenableColumns.DISPLAY_NAME))row[i]="capture.jpg";if(cols[i].equals(OpenableColumns.SIZE))row[i]=f.length();}
            c.addRow(row);return c;
        }catch(FileNotFoundException e){return null;}
    }
    public String getType(Uri u){return "image/jpeg";}
    public Uri insert(Uri u,ContentValues v){throw new UnsupportedOperationException();}
    public int delete(Uri u,String s,String[] a){throw new UnsupportedOperationException();}
    public int update(Uri u,ContentValues v,String s,String[] a){throw new UnsupportedOperationException();}
}
