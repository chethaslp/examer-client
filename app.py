from flask import Flask
from flask import request, abort, Response

import firebase_admin
from firebase_admin import credentials
from firebase_admin import db,messaging,auth
from firebase_admin.auth import UserNotFoundError

import os
import hashlib
import uuid
import json
import time
import requests
from difflib import SequenceMatcher
from datetime import datetime
from functools import lru_cache

from constants import *
from links import *

# Load Firebase credentials from environment if available, otherwise fall back to local cred.json
def _load_firebase_credentials():
	"""Resolve Firebase credentials from env or file.

	Priority:
	1) GOOGLE_APPLICATION_CREDENTIALS (file path)
	2) FIREBASE_CREDENTIALS_JSON or GOOGLE_APPLICATION_CREDENTIALS_JSON (JSON string)
	3) FIREBASE_CREDENTIALS (JSON string or file path)
	4) Local file cred.json (for local dev)
	"""
	import tempfile

	# 1) Direct file path via GOOGLE_APPLICATION_CREDENTIALS
	gac_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
	if gac_path and os.path.exists(gac_path):
		return credentials.Certificate(gac_path)

	# 2) JSON content via env vars
	json_env = (
		os.getenv("FIREBASE_CREDENTIALS_JSON")
		or os.getenv("GOOGLE_APPLICATION_CREDENTIALS_JSON")
		or os.getenv("FIREBASE_CREDENTIALS")
	)
	if json_env:
		try:
			# If it's JSON content, write to a temp file for the SDK
			cred_obj = json.loads(json_env)
			with tempfile.NamedTemporaryFile("w", delete=False, suffix=".json") as tf:
				json.dump(cred_obj, tf)
				temp_path = tf.name
			# Export for child libs that look for this var
			os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = temp_path
			return credentials.Certificate(temp_path)
		except json.JSONDecodeError:
			# If not JSON, treat it as a file path
			if os.path.exists(json_env):
				return credentials.Certificate(json_env)

	# 4) Fallback to local file for development
	if os.path.exists("cred.json"):
		return credentials.Certificate("cred.json")

	raise RuntimeError(
		"Firebase credentials not found. Set GOOGLE_APPLICATION_CREDENTIALS (path) "
		"or FIREBASE_CREDENTIALS_JSON / GOOGLE_APPLICATION_CREDENTIALS_JSON (JSON)."
	)

cred = _load_firebase_credentials()
app = Flask(__name__)
_init = False
DEBUG = True
token = 'test'

# ================= FUNCTIONS ====================

# Flask 3.x removed before_first_request; run this once via before_request with a guard
@app.before_request
def init(fb=None):
	global _init
	if not _init:
		global token
		firebase_admin.initialize_app(cred,{'databaseURL': "https://examerapp.firebaseio.com"})
		token = db.reference('client').child('token').get()
		if DEBUG: print(token)
		_init = True

async def getUser(uid):
	if not uid: return None
	return db.reference('users').child(uid).get(shallow=True)

def hash(txt):
	return str(hashlib.md5(hashlib.sha384(txt.encode()).digest()).hexdigest())

def similar_ratio(a, b):
    return SequenceMatcher(None, a, b).ratio()

async def evaluate_peer(exm_ans,exm_submit):
	submit_data = json.loads(exm_submit['data'])
	mark = 0
	data = []

	for i,a in enumerate(submit_data):
		ans = exm_ans[i]
		mark_awarded = False
		if (ans['a'] == '' or ans['a'][0] == '') and a != '':
			data.append({'m':1,'r':a,'ans':a})
			mark_awarded = True
			mark += 1
			break
		if ans['t'] == "1":
			for m in ans['a']:
				if m == a:
					data.append({'m':1,'r':a,'ans':m})
					mark_awarded = True
					mark += 1
					break
		elif ans['t'] == "0":
			for m in ans['a']:
				if round(similar_ratio(m,a),1) >= 0.6:
					data.append({'m':1,'r':a,'ans':ans['a'][0]})
					mark_awarded = True
					mark += 1
					break
		elif ans['t'] == "2" or ans['t'] == "3" or ans['t'] == "4":
			if a == ans['a']:
				data.append({'m':1,'r':a,'ans':a})
				mark_awarded = True
				mark += 1
		if not mark_awarded:
			data.append({'m':0,'r':a,'ans':ans['a'] if isinstance(ans['a'], str) else ans['a'][0]})

	return {'sus':exm_submit['sus_count'], 't':exm_submit['time_used'], 'm':mark, 'data': json.dumps(data)}

async def sendPush(topic,name):
    message = messaging.Message(
    	data={"type":"exm"},
    	android=messaging.AndroidConfig(
    		priority='normal',
    		notification=messaging.AndroidNotification(
    			title= name.title(),
    			body='An exam is added in the class !'
    		),
        ),
        topic=topic
    )
    return messaging.send(message)

# =================== CLASS ======================

@lru_cache
@app.route('/<get_token>/<path:cls_path>/getClass',methods=['POST'])
async def getClass(get_token,cls_path):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')

	try:
		if not uid:
			abort(401)
		auth.get_user(uid)
	except UserNotFoundError:
		abort(401)

	cls_data = db.reference('channels').child(cls_path).get()
	if not cls_data: abort(404)
	if request.form.get('p'):
		if cls_data['pw'] != hash(request.form.get("p")): abort(403)
	if DEBUG: print({"d": cls_data['d'], "s":True})
	return {"d": cls_data['d'], "s":True}

@app.route('/<get_token>/<path:cls_path>/getClassInfo',methods=['POST'])
async def getClassInfo(get_token,cls_path):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)

	cls_data = db.reference('channels').child(cls_path).get()
	if cls_data:
		cls_data['s'] = True
		if DEBUG: print(cls_data)
		return cls_data
	abort(404)

@app.route('/<get_token>/<path:cls_path>/accept_req',methods=['POST'])
async def acceptReq(get_token,cls_path):
	if get_token != token: abort(401)
	uid = request.form.get('uid')
	acc_uid = request.form.get('acc_uid')
	if not acc_uid: abort(401)
	usr = await getUser(uid)
	if not uid or not usr: abort(401)
	try: usr['role']
	except:abort(401)

	# Channel and pending request references
	chnl = db.reference('channels').child(cls_path)
	req_acc = db.reference('info/cls_atv').child(cls_path).child(acc_uid)

	if not req_acc.get():
		abort(404)

	# Fetch the accepted user's profile
	acc_user = await getUser(acc_uid)
	if not acc_user:
		abort(404)

	# Add accepted user to channel members
	chnl.child("members").update({
		acc_uid: {
			't': round(time.time()),
			'u': acc_uid,
			'n': acc_user.get('n', ''),
			'p': acc_user.get('dp', '')
		}
	})
	# Remove pending request
	req_acc.delete()
	# Log activity
	db.reference('info/cls_atv').child(cls_path).push({
		't': 's_a',
		'n': acc_user.get('n', ''),
		'uid': acc_uid,
		'tm': time.time(),
		'ra': uid
	})

	return {"s": True}
@app.route('/<get_token>/<uid>/createCls',methods=['POST'])
async def createCls(get_token,uid):
	if get_token != token: abort(401)
	uid = request.form.get('uid')
	usr = await getUser(uid)
	if not uid or not usr: abort(401)
	try: usr['role']
	except:abort(401)

	cls_code = str(uuid.uuid4())[:5]
	cls_n = request.form.get('cls_n')
	if db.reference("channels/exmr").child(cls_code).get(shallow=True):
		cls_code = str(uuid.uuid4())[:5]

	db.reference("channels/exmr").update({cls_code:{'t':round(time.time()),'adm':uid,'n':cls_n, 'type': "pb", "chnl": json.loads({"cls_n":cls_n,"class":"","institute":cls_n,"division":""})}})
	if DEBUG: print({'s':True, 'cls_path': "exmr/" + cls_code, 'link': generateClsLink(cls_code, cls_n)})
	return {'s':True, 'cls_path': "exmr/" + cls_code, 'link': generateClsLink(cls_code, cls_n)}

@app.route('/<get_token>/<uid>/deleteCls',methods=['POST'])
async def deleteCls(get_token,uid):
	if get_token != token: abort(401)
	uid = request.form.get('uid')
	usr = await getUser(uid)
	if not uid or not usr: abort(401)
	try: usr['role']
	except:abort(401)

	cls_code = request.form.get('cls_code')
	cls_adm = db.reference("channels/exmr").child(cls_code).child('adm').get()
	if not cls_adm == uid:
		abort(401)

	db.reference("channels/exmr").child(cls_code).delete()
	return {'s':True}

# ===================== SIGNUP ===========================

@app.route('/<get_token>/<uid>/signup',methods=['POST'])
async def signupUser(get_token,uid):
	id_token = request.form.get("id")
	if get_token != token or not uid or not id_token: abort(401)
	try:
		if not auth.verify_id_token(id_token)['uid'] == uid: abort(401)
	except: abort(401)
	user_data = db.reference('users').child(uid).get()
	if not user_data: abort(404)
	if request.form.get("cls_path"): cls_path = request.form.get("cls_path")
	else: cls_path = f"{user_data['inst_code']}/{user_data['cls_code']}"
	if not cls_path: abort(401)

	channel = db.reference('channels').child(cls_path)
	if request.form.get("m"):
		if channel.get()['pw'] == hash(request.form.get("p")):
			channel.child("mentors").update({uid:{'t':round(time.time()),'u':uid,'n':user_data['n'],'p':user_data['dp']}})
			msg_t = 'm_a'
		else: abort(403)
	elif channel.get()['type'] == 'pb':
		channel.child("members").update({uid:{'t':round(time.time()),'u':uid,'n':user_data['n'],'p':user_data['dp']}})
		msg_t = 's_a'
	elif channel.get()['type'] == 'pr':
		db.reference('info/cls_atv').child(cls_path).update({uid:{'t': "s_r", 'n': user_data['n'],'uid': uid, 'tm': time.time()}})
		return {'s':True,'st':"0"}
	db.reference('info/cls_atv').child(cls_path).push({'t': msg_t, 'n': user_data['n'],'uid': uid, 'tm': time.time()})
	return {'s':True,'st':"1"}

@app.route('/<get_token>/<path:cls_path>/updatePassword',methods=['POST'])
async def updatePassword(get_token,cls_path):
	if get_token != token: abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid): abort(401)

	cls_data = db.reference('channels').child(cls_path).get()
	if not cls_data: abort(404)
	if cls_data['adm'] != uid:
		abort(401)
	if cls_data['pw'] != hash(request.form.get('p')):
		abort(403)
	db.reference('channels').child(cls_path).update({"pw":hash(request.form.get('pn'))})
	return {'s':True}

@app.route('/<get_token>/<uid>/removeDp',methods=['POST'])
async def removeDp(get_token,uid):
	if get_token != token or not uid:
		abort(401)
	user_data = db.reference('users').child(uid).get()
	try:
		user_data['role']
	except:	
		user = db.reference('channels').child(f"{user_data['inst_code']}/{user_data['cls_code']}").child("members").child(user_data['uid']).get()
	else:
		user = db.reference('channels').child(f"{user_data['inst_code']}/{user_data['cls_code']}").child("mentors").child(user_data['uid']).get()

	if not user:
		abort(401)

	user.update({"p":""})

	return {'s':True}

@app.route('/<get_token>/<uid>/signout',methods=['POST'])
async def signoutUser(get_token,uid):
	if get_token != token or not uid:
		abort(401)
	user_data = db.reference('users').child(uid).get()
	if not user_data:
		abort(401)
	try:
		channel = db.reference('channels').child(f"{user_data['inst_code']}/{user_data['cls_code']}")
		try:
			user_data['role']
		except:
			channel.child("members").child(uid).delete()
		else:
			channel.child("mentors").child(uid).delete()
	except:
		return {'s':False}
	return {'s':True}

# ====================== EXAM ============================

async def addExamData(exm_key,d):
	d = json.loads(d)
	dt = {
			"data" : d[4],
			"exm_channels" : d[5],
			"exm_expire" :  d[1],
			"exm_instr" :  d[0],
			"exm_prefs" : {
				"auto_evlt" : True
			},
			"q_time" : d[2],
			"q_total" :  d[3],
			"exm_institute" : d[6],
			"exm_name" : d[7]
		}
	db.reference("exams").child(exm_key).update(dt)
	db.reference("exm_submits").child(exm_key).update({"exm_ans":d[8]})

@lru_cache
@app.route('/<get_token>/<exm_key>/getExmInfo',methods=['POST'])
async def getExmInfo(get_token,exm_key):
	if get_token != token:
		abort(401)

	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)

	try:
		exm_data = db.reference('exams').child(exm_key).get()
		if not exm_data:
			abort(404)
		try:
			del exm_data['data']
			del exm_data['q_errors']
		except KeyError:
			pass
		exm_data['s'] = True
		return exm_data
	except KeyError:
		abort(404)

@lru_cache
@app.route('/<get_token>/<exm_key>/getExmData',methods=['POST'])
async def getExmData(get_token,exm_key):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)

	try:
		exm_data = db.reference('exams').child(exm_key).get()
		if not exm_data:
			abort(404)
		try:
			del exm_data['q_errors']
		except KeyError:
			pass
		exm_data['s'] = True
		return exm_data
	except KeyError:
		abort(404)

@lru_cache
@app.route('/<get_token>/<exm_key>/submitExm',methods=['POST'])
async def submitExm(get_token,exm_key):
	if get_token != token:
		abort(401)
	if not set(['uid','d','t','n']) == set(request.form.keys()):
		abort(401)

	uid = request.form.get('uid')
	data_d = request.form.get('d')
	time_t = request.form.get('t')
	name_n = request.form.get('n')
	if not uid or not await getUser(uid):
		abort(401)

	data = {'uid':uid,'d':data_d,'t':time_t,'n':name_n}
	usr_exm_submit = db.reference('exm_submits').child(exm_key).child(uid)
	if usr_exm_submit.get(shallow=True):
		abort(409)
	usr_exm_submit.set(data)
	try:
		exm_prefs = db.reference('exams').child(exm_key).child("exm_prefs").get()
		auto_evlt = exm_prefs['auto_evlt']
	except:
		auto_evlt = False
	if usr_exm_submit.get(shallow=True):
		if DEBUG: print({'s':True,"auto_evlt": auto_evlt})
		return {'s':True,"auto_evlt": auto_evlt}
	abort(500)

@app.route('/<get_token>/<exm_key>/publishExm',methods=['POST'])
async def publishExm(get_token,exm_key):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)
	if request.form.get('d'):
		await addExamData(exm_key, request.form.get('d'))
	return await internal_publish(exm_key=exm_key)

@app.route('/<get_token>/<exm_key>/expireExm',methods=['POST'])
async def expireExm(get_token,exm_key):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)
	return await internal_expire(exm_key=exm_key)

@app.route('/<get_token>/<uid>/createExm',methods=['POST'])
async def createExm(get_token, uid):
	if get_token != token: 
		abort(401)
	usr = await getUser(uid)
	if not uid or not usr:abort(401)
	try: usr['role']
	except:abort(401)

	exm_key = str(uuid.uuid4())[:6]
	exm_name = request.form.get('exm_name')
	if db.reference("exams").child(exm_key).get(shallow=True):
		exm_key = str(uuid.uuid4())[:6]
	try:

		d = {'exm_key': exm_key,
			 'exm_name': exm_name,
			 'exm_institute': request.form.get('exm_institute'),
			 'exm_sa':uid,
			 'state':'x'}
		db.reference("exams").child(exm_key).set(d)
	except:
		return {'s':False}
	if DEBUG: print({'s':True,"exm_key":exm_key})
	return {'s':True,"exm_key":exm_key}

@app.route('/<get_token>/<exm_key>/updateExm',methods=['POST'])
async def updateExm(get_token, exm_key):
	if get_token != token: abort(401)
	uid = request.form.get('uid')
	usr = await getUser(uid)
	if not uid or not usr: abort(401)
	try: usr['role']
	except:abort(401)
	if db.reference(f'exams/{exm_key}').child('exm_sa').get() != uid: abort(401)

	try:
		d = {
			"data" : request.form.get('data'),
			"exm_channels" : request.form.get('exm_channels'),
			"exm_expire" : request.form.get('exm_expire'),
			"exm_instr" : request.form.get('exm_instr'),
			"exm_name" : request.form.get('exm_name'),
			"exm_prefs" : {
				"auto_evlt" : request.form.get('auto_evlt')
			},
			"q_time" : request.form.get('q_time'),
			"q_total" : request.form.get('q_total')
		}
		db.reference("exams").child(exm_key).update(d)
	except:
		return {'s':False}
	return {'s':True}

@app.route('/<get_token>/<exm_key>/removeExm',methods=['POST'])
async def removeExm(get_token, exm_key, exm = None):
	if not exm:
		if get_token != token: abort(401)
		uid = request.form.get('uid')
		usr = await getUser(uid)
		if not uid or not usr: abort(401)
		try: usr['role']
		except:abort(401)
		exm = db.reference('exams').child(exm_key).get()
		if not exm: abort(404)

	resp = {}
	resp['channels'] = []
	if request.form.get("cls_path"):
		exams = db.reference('channels/'+request.form.get("cls_path")).child('exams').get()
		if not exams: abort(404)
		for i,e in enumerate(exams):
			if e['exm_key'] == exm_key: 
				del exams[i]
				break
		return {'s':True}

	for channel in json.loads(exm['exm_channels']):
		channel_db = db.reference('channels/'+channel)
		try:
			exams = channel_db.child('exams').get()
			for i,e in enumerate(exams):
				if e['exm_key'] == exm_key:
					del exams[i]
					break
		except: pass
		else:
			channel_db.update({'exams':exams})
			resp['channels'].append(channel)
	resp['s'] = True
	if DEBUG: print(resp)
	return resp

@app.route('/<get_token>/<exm_key>/deleteExm',methods=['POST'])
async def deleteExm(get_token, exm_key):
	if get_token != token: abort(401)
	uid = request.form.get('uid')
	usr = await getUser(uid)
	if not uid or not usr: abort(401)
	try: usr['role']
	except:abort(401)

	exm_data = db.reference('exams').child(exm_key).get()
	if not exm_data: abort(404)
	if exm_data['state'] == "p": abort(409)
	if exm_data['exm_sa'] != uid: abort(401)

	await removeExm(token,exm_key,exm_data)
	db.reference('exams').child(exm_key).delete()
	return {'s':True}

# ==================== EVALUATE ==========================

@lru_cache
@app.route('/<get_token>/<exm_key>/evaluateAll',methods=['POST'])
async def evaluateAll(get_token,exm_key):
	if get_token != token: 
		abort(401)
	uid = request.form.get('uid')
	usr = await getUser(uid)
	if not uid or not usr:
		abort(401)
	try:
		usr['role']
	except:
		abort(401)
	uids = db.reference("exm_submits").child(exm_key).get(shallow=True)
	exm_ans = db.reference("exm_submits").child(exm_key).child("exm_ans")
	del uids['exm_ans']
	evlt_n = 0
	for uid in uids.keys():
		exm_submit = db.reference("exm_submits").child(exm_key).child(uid)
		try:
			exm_submit['evlt']
		except KeyError:
			evlt = await evaluate_peer(exm_ans, exm_submit['d'])
			db.reference("exm_submits").child(uid).update({"evlt": json.dumps(evlt)})
			evlt_n += 1

	return {'s':True,"n":evlt_n}

@lru_cache
@app.route('/<get_token>/<exm_key>/evaluate',methods=['POST'])
async def evaluate(get_token,exm_key):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)

	exm_ans = db.reference("exm_submits").child(exm_key).child("exm_ans").get()
	exm_submit = db.reference("exm_submits").child(exm_key).child(uid).get()

	exm_ans = json.loads(exm_ans)
	exm_submit = json.loads(exm_submit['d'])

	evlt = await evaluate_peer(exm_ans, exm_submit)
	db.reference("exm_submits").child(exm_key).child(uid).update({"evlt/d": json.dumps(evlt)})

	if DEBUG: print({'s':True,"m":evlt['m']})
	return {'s':True,"m":evlt['m']}

@lru_cache
@app.route('/<get_token>/<exm_key>/getResult',methods=['POST'])
async def getResult(get_token,exm_key):
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not await getUser(uid):
		abort(401)

	evlt = db.reference("exm_submits").child(exm_key).child(uid).child("evlt/d").get()
	if not evlt:
		abort(404)
	db.reference("exm_submits").child(exm_key).child(uid).update({"evlt/c":1})
	evlt = json.loads(evlt)
	evlt['s'] = True

	if DEBUG: print(evlt)
	return evlt

# ================== SCHEDULE ====================

@app.route('/<get_token>/<exm_key>/schedulePublish',methods=['POST'])
async def schedulePublish(get_token,exm_key):
	uid = request.form.get('uid')
	t = request.form.get("t")
	if get_token != token:
		abort(401)
	uid = request.form.get('uid')
	if not uid or not t or not await getUser(uid):
		abort(401)
	if request.form.get('d'):
		await addExamData(exm_key, request.form.get('d'))
	exm_data = db.reference('exams').child(exm_key).get()
	if exm_data['state'] == "p":
		abort(409)

	if exm_data['exm_sa'] != uid:
		abort(401)
	for ch in json.loads(exm_data['exm_channels']):
		db.reference('info/cls_atv').child(ch).push({'t': 'e_s', 'n': exm_data['exm_name'],'exm_key': exm_key, 'tm': time.time()})

	p = TrigPayload()
	p.f = f"{hash(exm_key)}/publish"
	p.s('tag_pub',exm_key)
	p.t = datetime.utcfromtimestamp(int(t)).replace(microsecond=0).isoformat()

	data = {
		"exm_key" : exm_key
	}
	resp = requests.post(p.url,params=p.g(),data=data)
	if json.loads(resp.text)['type'] == "OK":
		if exm_data['l']: exm_l = exm_data['l']
		else: exm_l = generateExmLink(exm_key, exm_data['exm_name'])

		db.reference('exams').child(exm_key).update({'state':'s','l':exm_l})
		if DEBUG: print({'s':True, 'l':exm_l})
		return {'s':True, 'l':exm_l}
	return {'s':False}

@app.route('/<get_token>/<exm_key>/schedulePublish',methods=['POST'])
async def scheduleExpire(get_token,exm_key,t=None):
	if not t:
		uid = request.form.get('uid')
		t = request.form.get("t")
		if get_token != token:
			abort(401)
		uid = request.form.get('uid')
		if not uid or not t or not await getUser(uid):
			abort(401)
		exm_data = db.reference('exams').child(exm_key).get()
		if exm_data['exm_sa'] != uid:
			abort(401)
		if exm_data['state'] != "p":
			exm_data.update({"exm_expire":t})
			return {'s':True}
		else:
			await unsheduleExm(token,exm_key,True)

	p = TrigPayload()
	p.f = f"{hash(exm_key)}/expire"
	p.s('tag_exp',exm_key)
	p.t = datetime.utcfromtimestamp(int(t)).replace(microsecond=0).isoformat()

	data = {
		"exm_key" : exm_key
	}
	resp = requests.post(p.url,params=p.g(),data=data)
	if json.loads(resp.text)['type'] == "OK":
		return {'s':True}
	return {'s':False}

@app.route('/<get_token>/<exm_key>/unsheduleExm',methods=['POST'])
async def unsheduleExm(get_token,exm_key,s=False):
	p = TrigPayload()
	if not s:
		if get_token != token:
			abort(401)
		uid = request.form.get('uid')
		if not uid or not getUser(uid):
			abort(401)
		if db.reference(f'exams/{exm_key}').child('exm_sa').get()['exm_sa'] != uid:
			abort(401)
		p.s('tag_pub',exm_key)
	p.s('tag_exp',exm_key)

	resp = requests.post(p.del_url,params=p.g())
	if json.loads(resp.text)['type'] == "OK":
		db.reference('exams').child(exm_key).update({'state':'x'})
		return {'s':True}
	return {'s':False}

# =================== OTHER =====================

@app.route('/bug',methods=['POST'])
async def bug_report():
	er_data = {
		'b_id': request.form.get('b_id'),
		'err_msg': request.form.get('err'),
		'model': request.form.get('model'),
		'sdk': request.form.get('sdk'),
		'android_v':request.form.get('v'),
		'usr': request.form.get('usr')
		}
	if not request.form.get('m'): _app = 's'
	else: _app = 'm'

	db.reference('bug').push({'t':request.form.get('t'),'uid':request.form.get('uid'),'app':_app,'err':er_data})
	return {'s':True},200

@app.route('/ATriggerVerify.txt',methods=['GET','POST'])
async def aTriggerVerify():
	return '3AF98F739FEE4D205824420EEF27A7C9'

# ================= INTERNAL ======================

@app.route('/internal/<key_hash>/expire',methods=['POST'])
async def internal_expire(key_hash=None,exm_key=None):
	if not exm_key:
		exm_key = request.form.get('exm_key')
	if key_hash:
		if key_hash == hash(request.form.get('exm_key')): exm_key = request.form.get('exm_key')
		else: return {'s':False}
	try:
		state = db.reference("exams").child(exm_key).child('state').get()
		if str(state) != "e":
			db.reference('exams').child(exm_key).update({"state":"e"})
			# db.reference('info/cls_atv').child(channel).push({'t': 'e_e', 'n': exm['exm_name'],'exm_key': exm_key, 'tm': time.time()})
			return {'s':True}
		return {'s':False}
	except Exception as e:
		print(e)
		abort(500)

@app.route('/internal/<key_hash>/publish',methods=['POST'])
async def internal_publish(key_hash=None,exm_key=None):
	if not exm_key:
		exm_key = request.form.get('exm_key')
	if key_hash:
		if key_hash == hash(request.form.get('exm_key')): exm_key = request.form.get('exm_key')
		else: return False

	resp = {}
	resp['channels'] = []
	try:
		exm = db.reference('exams').child(exm_key).get()
		exam = {}
		exam['exm_key'] = exm_key
		exam['exm_expire'] = exm['exm_expire']
		exam['exm_name'] = exm['exm_name']

		if exm['exm_channels']:
			for channel in json.loads(exm['exm_channels']):
				exm_already_exists = False
				channel_db = db.reference('channels/'+channel)
				try:
					exams = channel_db.child('exams').get()
					for e in exams:
						if e['exm_key'] == exm_key:
							exm_already_exists = True
				except KeyError:
					exams = []
				if not exm_already_exists:
					exams.append(exam)
					channel_db.update({'exams': exams})
					resp['channels'].append(channel)
					db.reference('info/cls_atv').child(channel).push({'t': 'e_p', 'n': exm['exm_name'],'exm_key': exm_key, 'tm': time.time()})
					await sendPush(channel.split('/')[1],exam['exm_name'])

		try: exm['l']
		except: resp['l'] = generateExmLink(exm_key, exam['exm_name'])
		else: resp['l'] = exm['l']
		db.reference('exams').child(exm_key).update({"state":"p","l":resp['l']})
		await scheduleExpire(token,exm_key,t=exm['exm_expire'])

		resp['s'] = True
		if DEBUG: print(resp)
		return resp
	except Exception as e:
		print(e)
		abort(500)

@app.route('/internal/refresh_key',methods=['POST'])
async def internal_token_refresh():
	if not request.form.get('token') == "033bac2e-189a-4506-b298-c6e49157b226":
		abort(401)
	global token
	token = str(uuid.uuid4()).replace('-', '')
	db.reference('client').update({'token':token})
	print(f"!=> TOKEN REFRESHED -> {token}")
	return {"token": token},200

# ================= ERROR HANDLERS =====================

@app.errorhandler(401)
async def error_401(er):
	d = {
		 'er':401,
		 'ip':request.environ.get('HTTP_X_REAL_IP', request.remote_addr),
		 'data': json.dumps(request.form),
		 'req_url': request.url,
		 'token':token
		}
	db.reference('bug').push(d)
	return {'er':'401','s':False,'er_msg':'Hmmm.. Looks Suspecious. Reported Issue to Admin.'},401
@app.errorhandler(403)
async def error_403(er):
	return {'er':'403','s':False,'er_msg':'Unauthorized.'},403
@app.errorhandler(404)
async def error_404(er):
	return {'er':'404','s':False,'er_msg':'Not Found.'},404
@app.errorhandler(409)
async def error_409(er):
	return {'er':'409','s':False,'er_msg':'Already Exists.'},409
@app.errorhandler(500)
async def error_500(er):
	d = {
		 'er':500,
		 'ip':request.environ.get('HTTP_X_REAL_IP', request.remote_addr),
		 'data': json.dumps(request.form),
		 'req_url': request.url,
		 'token':token
		}
	db.reference('bug').push(d)
	return {'er':'500','s':False,'er_msg':'Server Error. Please try again later.'},500

# =====================================================

if __name__ == "__main__":
	port = int(os.environ.get("PORT", 5000))
	app.run(port=port)


