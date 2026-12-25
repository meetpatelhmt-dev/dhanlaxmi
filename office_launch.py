from pathlib import Path
import sys,os
sys.path.insert(0,str(Path(__file__).resolve().parent/'app'))
import office_client
pair=os.environ.pop('DHANLAXMI_PAIR','')
if __name__=='__main__':
    print('Dhanlaxmi | Manual office connector')
    print('Keep this window open until the sync finishes.')
    print('Open http://127.0.0.1:8846 in your browser.')
    if not pair:
        print('Preview mode. Pair with the cloud before using Admin sign-in.')
    try:office_client.serve(pair)
    except KeyboardInterrupt:pass
    except OSError:print('Unable to start. Check whether another connector is already open.')
