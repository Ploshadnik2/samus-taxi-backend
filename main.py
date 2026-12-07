from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
from datetime import datetime
import sqlite3, hashlib, os

DB = os.environ.get('SAMUS_TAXI_DB', os.path.join(os.path.dirname(__file__), 'samus_taxi.db'))
app = FastAPI(title='Такси Самусь API')
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['*'], allow_headers=['*'])

def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
def now(): return datetime.now().isoformat(timespec='seconds')
def digest(s): return hashlib.sha256(s.encode('utf-8')).hexdigest()
def current(token):
    c=db(); r=c.execute('SELECT * FROM users WHERE id=?',(token,)).fetchone(); c.close()
    if not r: raise HTTPException(401,'Требуется войти в аккаунт')
    return r

def ensure_role(u, role):
    if u['role'] != role: raise HTTPException(403, 'Недоступно для этого типа аккаунта')
def safe(r):
    d=dict(r); d.pop('password',None); return d

def init():
    c=db(); c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,phone TEXT UNIQUE NOT NULL,password TEXT NOT NULL,role TEXT NOT NULL,car_make TEXT,car_color TEXT,car_number TEXT,payout_phone TEXT,bank TEXT,on_line INTEGER DEFAULT 0,line_joined_at TEXT,ignored INTEGER DEFAULT 0,created_at TEXT);
    CREATE TABLE IF NOT EXISTS rides(id INTEGER PRIMARY KEY AUTOINCREMENT,passenger_id INTEGER NOT NULL,driver_id INTEGER,from_address TEXT NOT NULL,to_address TEXT NOT NULL,price INTEGER NOT NULL,status TEXT NOT NULL,created_at TEXT,accepted_at TEXT,completed_at TEXT,offer_until REAL,ignored_drivers TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,ride_id INTEGER NOT NULL,sender_id INTEGER NOT NULL,text TEXT NOT NULL,created_at TEXT);
    CREATE TABLE IF NOT EXISTS driver_messages(id INTEGER PRIMARY KEY AUTOINCREMENT,sender_id INTEGER NOT NULL,text TEXT NOT NULL,created_at TEXT);
    '''); c.commit(); c.close()
init()
class Reg(BaseModel):
    name:str; phone:str; password:str; role:str='passenger'; car_make:Optional[str]=None; car_color:Optional[str]=None; car_number:Optional[str]=None; payout_phone:Optional[str]=None; bank:Optional[str]=None
class Login(BaseModel): phone:str; password:str
class Line(BaseModel): token:str; on_line:bool
class Token(BaseModel): token:str
class Ride(BaseModel): token:str; from_address:str; to_address:str
class Msg(BaseModel): token:str; text:str

def assign(c,rid):
    r=c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone()
    if not r or r['status'] in ('accepted','started','completed','cancelled'): return
    excluded=[x for x in (r['ignored_drivers'] or '').split(',') if x]
    busy="AND NOT EXISTS(SELECT 1 FROM rides z WHERE z.driver_id=u.id AND z.status IN ('offered','accepted','started'))"
    q="SELECT u.* FROM users u WHERE u.role='driver' AND u.on_line=1 "+busy
    args=[]
    if excluded: q += ' AND u.id NOT IN ('+','.join('?'*len(excluded))+')'; args=excluded
    d=c.execute(q+' ORDER BY u.line_joined_at,u.id LIMIT 1',args).fetchone()
    if not d:
        if excluded: c.execute("UPDATE rides SET ignored_drivers='' WHERE id=?",(rid,)); assign(c,rid)
        return
    c.execute("UPDATE rides SET driver_id=?,status='offered',offer_until=? WHERE id=?",(d['id'],datetime.now().timestamp()+10,rid))

def assign_waiting(c):
    for r in c.execute("SELECT id FROM rides WHERE status='searching' ORDER BY created_at,id").fetchall(): assign(c,r['id'])

def expire_offer(c,u,r):
    ids=[x for x in (r['ignored_drivers'] or '').split(',') if x and x!=str(u['id'])]; ids.append(str(u['id']))
    c.execute("UPDATE users SET ignored=ignored+1,on_line=CASE WHEN ignored+1>=3 THEN 0 ELSE on_line END WHERE id=?",(u['id'],))
    c.execute("UPDATE rides SET driver_id=NULL,status='searching',offer_until=NULL,ignored_drivers=? WHERE id=?",(','.join(ids),r['id']))
    assign(c,r['id'])

@app.get('/api/health')
def health(): return {'ok':True,'service':'Такси Самусь','price':150}
@app.post('/api/register')
def register(x:Reg):
    if not x.name.strip() or not x.phone.strip() or not x.password: raise HTTPException(400,'Заполните имя, телефон и пароль')
    if x.role=='driver' and not all((x.car_make,x.car_color,x.car_number,x.payout_phone,x.bank)): raise HTTPException(400,'Заполните данные автомобиля и реквизиты перевода')
    c=db()
    try:
        q=c.execute('INSERT INTO users(name,phone,password,role,car_make,car_color,car_number,payout_phone,bank,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(x.name.strip(),x.phone.strip(),digest(x.password),x.role,x.car_make,x.car_color,x.car_number,x.payout_phone,x.bank,now())); c.commit(); return {'token':str(q.lastrowid),'user':safe(c.execute('SELECT * FROM users WHERE id=?',(q.lastrowid,)).fetchone())}
    except sqlite3.IntegrityError: raise HTTPException(409,'Такой номер уже зарегистрирован')
    finally: c.close()
@app.post('/api/login')
def login(x:Login):
    c=db(); r=c.execute('SELECT * FROM users WHERE phone=? AND password=?',(x.phone.strip(),digest(x.password))).fetchone(); c.close()
    if not r: raise HTTPException(401,'Неверный телефон или пароль')
    return {'token':str(r['id']),'user':safe(r)}
@app.get('/api/me')
def me(token:str): return safe(current(token))
@app.post('/api/line')
def line(x:Line):
    u=current(x.token); ensure_role(u,'driver'); c=db()
    c.execute('UPDATE users SET on_line=?,line_joined_at=?,ignored=0 WHERE id=?',(int(x.on_line),now() if x.on_line else None,u['id']))
    if not x.on_line:
        for r in c.execute("SELECT id FROM rides WHERE driver_id=? AND status='offered'",(u['id'],)).fetchall():
            c.execute("UPDATE rides SET driver_id=NULL,status='searching',offer_until=NULL WHERE id=?",(r['id'],))
    assign_waiting(c)
    c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone(); c.close(); return safe(r)
@app.get('/api/online-drivers')
def online(token:str):
    current(token); c=db(); a=[dict(x) for x in c.execute("SELECT id,name,car_make,car_color,car_number,line_joined_at FROM users WHERE role='driver' AND on_line=1 ORDER BY line_joined_at,id")]; c.close(); return a
@app.post('/api/rides')
def create(x:Ride):
    u=current(x.token); ensure_role(u,'passenger')
    if not x.from_address.strip() or not x.to_address.strip(): raise HTTPException(400,'Заполните поля «Откуда» и «Куда»')
    c=db(); q=c.execute('INSERT INTO rides(passenger_id,from_address,to_address,price,status,created_at) VALUES(?,?,?,?,?,?)',(u['id'],x.from_address.strip(),x.to_address.strip(),150,'searching',now())); assign(c,q.lastrowid); c.commit(); r=dict(c.execute('SELECT * FROM rides WHERE id=?',(q.lastrowid,)).fetchone()); c.close(); return r
@app.get('/api/offers')
def offers(token:str):
    u=current(token)
    if u['role']!='driver' or not u['on_line']: return []
    c=db(); rows=c.execute("SELECT r.*,p.name passenger_name,p.phone passenger_phone FROM rides r JOIN users p ON p.id=r.passenger_id WHERE r.driver_id=? AND r.status='offered'",(u['id'],)).fetchall(); out=[]
    for r in rows:
        if r['offer_until'] and float(r['offer_until']) < datetime.now().timestamp(): expire_offer(c,u,r)
        else: out.append(dict(r))
    c.commit(); c.close(); return out
@app.post('/api/rides/{rid}/accept')
def accept(rid:int,x:Token):
    u=current(x.token); c=db(); q=c.execute("UPDATE rides SET status='accepted',accepted_at=?,offer_until=NULL WHERE id=? AND driver_id=? AND status='offered'",(now(),rid,u['id'])); c.commit(); c.close(); return {'ok':bool(q.rowcount)}
@app.get('/api/rides')
def rides(token:str):
    u=current(token); c=db(); q=("SELECT r.*,d.name driver_name,d.car_make,d.car_color,d.car_number,d.payout_phone,d.bank FROM rides r LEFT JOIN users d ON d.id=r.driver_id WHERE r.passenger_id=? ORDER BY r.id DESC" if u['role']=='passenger' else "SELECT r.*,p.name passenger_name,p.phone passenger_phone FROM rides r JOIN users p ON p.id=r.passenger_id WHERE r.driver_id=? ORDER BY r.id DESC"); a=[dict(x) for x in c.execute(q,(u['id'],))]; c.close(); return a
@app.post('/api/rides/{rid}/cancel')
def cancel(rid:int,x:Token):
    u=current(x.token); c=db(); q=c.execute("UPDATE rides SET status='cancelled',offer_until=NULL WHERE id=? AND (passenger_id=? OR driver_id=?) AND status NOT IN ('completed','cancelled')",(rid,u['id'],u['id'])); c.commit(); c.close(); return {'ok':bool(q.rowcount)}
@app.post('/api/rides/{rid}/status')
def status(rid:int,x:dict):
    u=current(x['token']); ensure_role(u,'driver'); st=x.get('status')
    if st not in ('started','completed'): raise HTTPException(400,'Недопустимый статус')
    c=db(); q=c.execute('UPDATE rides SET status=?,completed_at=? WHERE id=? AND driver_id=? AND status IN (\'accepted\',\'started\')',(st,now() if st=='completed' else None,rid,u['id']));
    if q.rowcount and st=='completed': assign_waiting(c)
    c.commit(); c.close(); return {'ok':bool(q.rowcount)}
@app.get('/api/rides/{rid}/messages')
def messages(rid:int,token:str):
    u=current(token); c=db(); ride=c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone()
    if not ride or u['id'] not in (ride['passenger_id'],ride['driver_id']): c.close(); raise HTTPException(403,'Чат недоступен')
    a=[dict(x) for x in c.execute('SELECT m.*,u.name sender_name FROM messages m JOIN users u ON u.id=m.sender_id WHERE ride_id=? ORDER BY m.id',(rid,))]; c.close(); return a
@app.post('/api/rides/{rid}/messages')
def message(rid:int,x:Msg):
    u=current(x.token)
    if not x.text.strip(): raise HTTPException(400,'Пустое сообщение')
    c=db(); ride=c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone()
    if not ride or u['id'] not in (ride['passenger_id'],ride['driver_id']): c.close(); raise HTTPException(403,'Чат недоступен')
    q=c.execute('INSERT INTO messages(ride_id,sender_id,text,created_at) VALUES(?,?,?,?)',(rid,u['id'],x.text.strip(),now())); c.commit(); a=dict(c.execute('SELECT m.*,u.name sender_name FROM messages m JOIN users u ON u.id=m.sender_id WHERE m.id=?',(q.lastrowid,)).fetchone()); c.close(); return a
@app.get('/api/rides/{rid}/unread')
def unread(rid:int,token:str):
    u=current(token); c=db(); ride=c.execute('SELECT * FROM rides WHERE id=?',(rid,)).fetchone()
    if not ride or u['id'] not in (ride['passenger_id'],ride['driver_id']): c.close(); raise HTTPException(403,'Чат недоступен')
    n=c.execute('SELECT COUNT(*) n FROM messages WHERE ride_id=? AND sender_id!=?',(rid,u['id'])).fetchone()['n']; c.close(); return {'count':n}
@app.get('/api/driver-chat')
def driver_chat(token:str):
    u=current(token)
    if u['role']!='driver' or not u['on_line']: raise HTTPException(403,'Общий чат доступен только водителям на линии')
    c=db(); a=[dict(x) for x in c.execute('SELECT m.*,u.name sender_name FROM driver_messages m JOIN users u ON u.id=m.sender_id ORDER BY m.id')]; c.close(); return a
@app.get('/api/driver-chat/unread')
def driver_chat_unread(token:str,after:int=0):
    u=current(token)
    if u['role']!='driver' or not u['on_line']: raise HTTPException(403,'Общий чат доступен только водителям на линии')
    c=db(); n=c.execute('SELECT COUNT(*) n FROM driver_messages WHERE id>? AND sender_id!=?',(after,u['id'])).fetchone()['n']; c.close(); return {'count':n}
@app.post('/api/driver-chat')
def driver_chat_send(x:Msg):
    u=current(x.token)
    if u['role']!='driver' or not u['on_line']: raise HTTPException(403,'Общий чат доступен только водителям на линии')
    if not x.text.strip(): raise HTTPException(400,'Пустое сообщение')
    c=db(); q=c.execute('INSERT INTO driver_messages(sender_id,text,created_at) VALUES(?,?,?)',(u['id'],x.text.strip(),now())); c.commit(); a=dict(c.execute('SELECT m.*,u.name sender_name FROM driver_messages m JOIN users u ON u.id=m.sender_id WHERE m.id=?',(q.lastrowid,)).fetchone()); c.close(); return a
