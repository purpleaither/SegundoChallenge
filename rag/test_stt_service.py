import io
import unittest
import wave
from unittest.mock import patch
from types import SimpleNamespace
from fastapi import HTTPException
from fastapi.testclient import TestClient
import stt_service as stt

def wav(seconds=0.1):
    data=io.BytesIO()
    with wave.open(data,'wb') as w:
        w.setparams((1,2,16000,0,'NONE','not compressed'))
        w.writeframes(b'\0\0'*int(16000*seconds))
    return data.getvalue()

class SttTests(unittest.TestCase):
    def setUp(self):
        self.previous_fast=stt.FAST_PREVIEW
        stt.FAST_PREVIEW=False
        self.previous=stt.model
        self.previous_preview=stt.preview_model
        self.previous_single=stt.SINGLE_MODEL
        self.previous_model_name=stt.MODEL_NAME
        self.previous_preview_name=stt.PREVIEW_MODEL_NAME
        stt.MODEL_NAME='large-v3-turbo'
        stt.PREVIEW_MODEL_NAME='small'
        stt.SINGLE_MODEL=False
        self.calls=[]
        def transcribe(audio,**kwargs):
            self.calls.append(kwargs)
            return iter([SimpleNamespace(text=' Preciso de ajuda. ',no_speech_prob=0.1)]),None
        stt.model=SimpleNamespace(transcribe=transcribe)
        stt.preview_model=stt.model
        self.client=TestClient(stt.app)
    def tearDown(self):
        stt.FAST_PREVIEW=self.previous_fast
        stt.model=self.previous
        stt.preview_model=self.previous_preview
        stt.SINGLE_MODEL=self.previous_single
        stt.MODEL_NAME=self.previous_model_name
        stt.PREVIEW_MODEL_NAME=self.previous_preview_name
        self.client.close()
    def test_transcription_and_health(self):
        self.assertEqual(self.client.get('/api/stt/health').status_code,200)
        r=self.client.post('/api/stt',content=wav(),headers={'Content-Type':'audio/wav'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()['text'],'Preciso de ajuda.')
        self.assertIn('no-store',r.headers['cache-control'])
        self.assertEqual(self.calls[0]['language'],'pt')
    def test_preview_uses_fast_model(self):
        r=self.client.post('/api/stt?preview=true',content=wav(),headers={'Content-Type':'audio/wav'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.calls[0]['beam_size'],3)

    def test_published_small_fast_preview_reference(self):
        stt.FAST_PREVIEW=True
        for route in ('/api/stt?preview=true','/api/stt'):
            self.assertEqual(self.client.post(route,content=wav(),headers={'Content-Type':'audio/wav'}).status_code,200)
        self.assertEqual([c['beam_size'] for c in self.calls],[1,5])
        self.assertEqual([c['without_timestamps'] for c in self.calls],[True,False])
        self.assertEqual([c['condition_on_previous_text'] for c in self.calls],[False,True])

    def test_single_model_releases_preview_before_final_allocation(self):
        stt.SINGLE_MODEL=True
        stt.model=None
        def create(name):
            self.assertIsNone(stt.preview_model)
            self.assertEqual(name,stt.MODEL_NAME)
            return SimpleNamespace(transcribe=lambda *a,**k:(iter([]),None))
        with patch.object(stt,'create_model',side_effect=create) as factory:
            self.assertEqual(self.client.post('/api/stt',content=wav(),headers={'Content-Type':'audio/wav'}).status_code,200)
            self.assertEqual(self.client.post('/api/stt',content=wav(),headers={'Content-Type':'audio/wav'}).status_code,200)
            self.assertEqual(factory.call_count,1)

    def test_single_model_releases_final_before_preview_allocation(self):
        stt.SINGLE_MODEL=True
        stt.preview_model=None
        def create(name):
            self.assertIsNone(stt.model)
            self.assertEqual(name,stt.PREVIEW_MODEL_NAME)
            return SimpleNamespace(transcribe=lambda *a,**k:(iter([]),None))
        with patch.object(stt,'create_model',side_effect=create):
            self.assertEqual(self.client.post('/api/stt?preview=true',content=wav(),headers={'Content-Type':'audio/wav'}).status_code,200)
            self.assertEqual(self.client.get('/api/stt/health').status_code,200)

    def test_single_shared_model_reused_for_preview_and_final(self):
        stt.SINGLE_MODEL=True
        stt.MODEL_NAME=stt.PREVIEW_MODEL_NAME='medium'
        stt.model=stt.preview_model=None
        def transcribe(audio, **kwargs):
            self.calls.append(kwargs)
            return iter([SimpleNamespace(text='Tarifa Social de Energia', no_speech_prob=0.1)]), None
        engine=SimpleNamespace(transcribe=transcribe)
        with patch.object(stt,'create_model',return_value=engine) as factory:
            for route in ['/api/stt?preview=true','/api/stt','/api/stt?preview=true','/api/stt']:
                response=self.client.post(route,content=wav(),headers={'Content-Type':'audio/wav'})
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['text'],'Tarifa Social de Energia')
                self.assertIs(stt.model,engine)
                self.assertIs(stt.preview_model,engine)
            factory.assert_called_once_with('medium')
            self.assertEqual([c['beam_size'] for c in self.calls],[3,5,3,5])
            self.assertEqual(self.client.get('/api/stt/health').json()['model'],'medium')

    def test_invalid_empty_and_oversize(self):
        for data,mime,status in [(b'x','text/plain',415),(b'','audio/wav',422),(b'x','audio/wav',422),(b'x'*(stt.MAX_BYTES+1),'audio/webm',413)]:
            self.assertEqual(self.client.post('/api/stt',content=data,headers={'Content-Type':mime}).status_code,status)
    def test_duration_limit(self):
        with self.assertRaises(HTTPException) as error: stt.decode_audio(wav(61))
        self.assertEqual(error.exception.status_code,413)
    def test_busy_unavailable_silence(self):
        stt.lock.acquire()
        try:
            self.assertEqual(self.client.post('/api/stt',content=wav(),headers={'Content-Type':'audio/wav'}).status_code,429)
        finally: stt.lock.release()
        stt.model=None
        self.assertEqual(self.client.post('/api/stt',content=wav(),headers={'Content-Type':'audio/wav'}).status_code,503)
        stt.model=SimpleNamespace(transcribe=lambda *a,**k:(iter([]),None))
        self.assertEqual(self.client.post('/api/stt',content=wav(),headers={'Content-Type':'audio/wav'}).json()['text'],'')

if __name__=='__main__': unittest.main()
