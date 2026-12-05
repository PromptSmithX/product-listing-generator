from tests.test_queue import engine


def test_quota_exact_shape_local_only(engine,staff_client):
    response=staff_client.get('/api/quota')
    assert response.status_code==200
    result=response.json()
    assert set(result)=={'keys','model','project_label','mock','quota_date','timezone','provider_rpm','provider_rpd','app_rpm','app_rpd','rpm_used','used_today','external_used_adjustment','remaining_today','tpm_limit','estimated_tokens_last_minute','queue_size','running','queue_paused','circuit_open','backoff_until','next_reset_at','next_reset_pacific','per_user_daily_cap','user_used_today','worker_running','estimate_only'}
    assert result['mock'] and result['estimate_only'] and not result['worker_running']
    assert result['tpm_limit'] is None and result['remaining_today']==480
    engine.enqueue(engine.make_product())
    engine.worker().run_once()
    result=staff_client.get('/api/quota').json()
    assert result['used_today']==1 and result['user_used_today']==0 and result['remaining_today']==479
    assert engine.scalar('SELECT COUNT(*) FROM api_attempts')==1


def test_quota_requires_session(client):
    assert client.get('/api/quota').status_code==401
