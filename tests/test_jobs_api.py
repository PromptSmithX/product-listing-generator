import json

from tests.test_queue import engine


def test_jobs_api_safe_shape_and_confirmation(engine, staff_client):
    # engine actor and authenticated staff intentionally differ; make owned products.
    actor = staff_client.get('/api/auth/me').json()['user']
    product = engine.make_product(owner=actor)
    body = dict(product_ids=[product],mode='generate_all',idempotency_key='request')
    result=staff_client.post('/api/jobs',json=body)
    assert result.status_code==202
    job=result.json()['items'][0]
    assert result.json()['accepted']==1 and job['state']=='queued'
    assert set(job)=={'id','user_id','product_id','base_revision_id','mode','state','attempts','retry_at','lease_until','error_code','error_message','discard_result','result','created_at','updated_at','started_at','finished_at'}
    assert 'input_snapshot' not in result.text and 'IMMUTABLE' not in result.text
    assert staff_client.post('/api/jobs',json=body).json()['items'][0]['id']==job['id']
    assert staff_client.get('/api/jobs').json()['total']==1
    assert staff_client.get('/api/jobs/'+job['id']).json()==job
    assert staff_client.post('/api/jobs',json={**body,'force':True}).status_code==422
    assert staff_client.post('/api/jobs',json={**body,'mode':'refresh_from_title'}).status_code==422
    assert staff_client.post('/api/jobs/'+job['id']+'/retry',json={}).status_code==422
    assert staff_client.post('/api/jobs/'+job['id']+'/cancel',json={}).json()['state']=='canceled'
    assert not engine.scalar('SELECT COUNT(*) FROM api_attempts')


def test_staff_cannot_view_cancel_retry_other_jobs(engine,staff_client,second_staff_client):
    actor=staff_client.get('/api/auth/me').json()['user']
    product=engine.make_product(owner=actor)
    body=dict(product_ids=[product],mode='generate_all',idempotency_key='private')
    job=staff_client.post('/api/jobs',json=body).json()['items'][0]
    assert second_staff_client.get('/api/jobs').json()['items']==[]
    assert second_staff_client.get('/api/jobs/'+job['id']).status_code==404
    assert second_staff_client.get('/api/jobs',params={'product_id':product}).status_code==404
    assert second_staff_client.get('/api/jobs',params={'owner_id':actor['id']}).status_code==403
    assert second_staff_client.post('/api/jobs/'+job['id']+'/cancel',json={}).status_code==404
    assert second_staff_client.post('/api/jobs/'+job['id']+'/retry',json={'confirm_quota':True}).status_code==404
    assert second_staff_client.post('/api/jobs',json=body).status_code==404
    assert engine.row('jobs',job['id'])['state']=='queued'


def test_retry_confirmation_and_cumulative_attempts(engine,staff_client):
    actor=staff_client.get('/api/auth/me').json()['user']
    job=engine.enqueue(engine.make_product(owner=actor),user=actor)
    from app.services.gemini import FakeGeminiClient,GeminiError
    worker=engine.worker(FakeGeminiClient([GeminiError('bad_request')]))
    worker.run_once()
    result=staff_client.post('/api/jobs/'+job['id']+'/retry',json={'confirm_quota':True})
    assert result.status_code==200 and result.json()['attempts']==1 and result.json()['state']=='queued'
    assert staff_client.post('/api/jobs/'+job['id']+'/retry',json={'confirm_quota':True}).status_code==409


def test_invalid_body_and_csrf(engine,staff_client,client):
    assert client.get('/api/jobs').status_code==401
    actor=staff_client.get('/api/auth/me').json()['user']
    product=engine.make_product(owner=actor)
    body=dict(product_ids=[product],mode='generate_all',idempotency_key='invalid')
    assert staff_client.post('/api/jobs',json={**body,'extra':1}).status_code==422
    assert staff_client.post('/api/jobs',json={**body,'product_ids':[product,product]}).status_code==422
    assert staff_client.post('/api/jobs',json={**body,'product_ids':[]}).status_code==422
    assert staff_client.post('/api/jobs',json={**body,'mode':'test_api'}).status_code==422
    staff_client.headers.pop('X-CSRF-Token')
    assert staff_client.post('/api/jobs',json=body).status_code==403
