import sqlite3, os, datetime as dt, uuid, sys
root = sys.argv[1]
os.makedirs(root+"/Messages", exist_ok=True)
os.makedirs(root+"/AB/Sources/ABC-123", exist_ok=True)
db = root+"/Messages/chat.db"
if os.path.exists(db): os.remove(db)
c = sqlite3.connect(db); c.execute("PRAGMA journal_mode=WAL")
c.executescript("""
CREATE TABLE handle (ROWID INTEGER PRIMARY KEY AUTOINCREMENT UNIQUE, id TEXT NOT NULL, country TEXT, service TEXT NOT NULL, uncanonicalized_id TEXT, person_centric_id TEXT);
CREATE TABLE chat (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT UNIQUE NOT NULL, style INTEGER, state INTEGER, account_id TEXT, properties BLOB, chat_identifier TEXT, service_name TEXT, room_name TEXT, account_login TEXT, is_archived INTEGER DEFAULT 0, last_addressed_handle TEXT, display_name TEXT, group_id TEXT, is_filtered INTEGER DEFAULT 0);
CREATE TABLE message (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT UNIQUE NOT NULL, text TEXT, replace INTEGER DEFAULT 0, service_center TEXT, handle_id INTEGER DEFAULT 0, subject TEXT, country TEXT, attributedBody BLOB, version INTEGER DEFAULT 0, type INTEGER DEFAULT 0, service TEXT, account TEXT, account_guid TEXT, error INTEGER DEFAULT 0, date INTEGER, date_read INTEGER, date_delivered INTEGER, is_delivered INTEGER DEFAULT 0, is_finished INTEGER DEFAULT 0, is_emote INTEGER DEFAULT 0, is_from_me INTEGER DEFAULT 0, is_empty INTEGER DEFAULT 0, is_read INTEGER DEFAULT 0, cache_has_attachments INTEGER DEFAULT 0, item_type INTEGER DEFAULT 0, group_action_type INTEGER DEFAULT 0, associated_message_guid TEXT DEFAULT NULL, associated_message_type INTEGER DEFAULT 0, balloon_bundle_id TEXT DEFAULT NULL, thread_originator_guid TEXT);
CREATE TABLE chat_message_join (chat_id INTEGER REFERENCES chat (ROWID) ON DELETE CASCADE, message_id INTEGER REFERENCES message (ROWID) ON DELETE CASCADE, message_date INTEGER DEFAULT 0, PRIMARY KEY (chat_id, message_id));
CREATE TABLE chat_handle_join (chat_id INTEGER REFERENCES chat (ROWID) ON DELETE CASCADE, handle_id INTEGER REFERENCES handle (ROWID) ON DELETE CASCADE, UNIQUE(chat_id, handle_id));
CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT UNIQUE NOT NULL, filename TEXT, mime_type TEXT, transfer_name TEXT);
CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER, UNIQUE(message_id, attachment_id));
""")
EPOCH = dt.datetime(2001,1,1,tzinfo=dt.timezone.utc)
now = dt.datetime.now(dt.timezone.utc)
def t(days=0, hours=0): return int(((now - dt.timedelta(days=days, hours=hours)) - EPOCH).total_seconds()*1e9)
def body(text):
    b = text.encode()
    ln = bytes([len(b)]) if len(b) < 0x80 else b"\x81" + len(b).to_bytes(2,"little")
    return b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + ln + b + b"\x86\x84\x02iI\x01\x05\x92\x84\x84\x84\x0cNSDictionary\x00"
handles = {}
def handle(hid, svc="iMessage"):
    if (hid,svc) not in handles:
        handles[(hid,svc)] = c.execute("INSERT INTO handle(id,service) VALUES(?,?)",(hid,svc)).lastrowid
    return handles[(hid,svc)]
def chat(ident, hids, style=45, name=None, svc="iMessage"):
    cid = c.execute("INSERT INTO chat(guid,style,chat_identifier,service_name,display_name) VALUES(?,?,?,?,?)",
        ("%s;%s;%s"%(svc, "+" if style==43 else "-", ident), style, ident, svc, name)).lastrowid
    for h in hids: c.execute("INSERT INTO chat_handle_join VALUES(?,?)",(cid, handle(h, svc)))
    return cid
def msg(cid, hid, text, when, me=0, ab=False, assoc=0, assoc_guid=None, item=0, attach=None, read=1, svc="iMessage"):
    g = str(uuid.uuid4()).upper()
    mid = c.execute("""INSERT INTO message(guid,text,attributedBody,handle_id,date,is_from_me,is_read,associated_message_type,associated_message_guid,item_type,cache_has_attachments,service)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (g, None if ab else text, body(text) if (ab and text) else None,
        handle(hid, svc) if hid else 0, when, me, read, assoc, assoc_guid, item, 1 if attach else 0, svc)).lastrowid
    c.execute("INSERT INTO chat_message_join VALUES(?,?,?)",(cid,mid,when))
    if attach:
        aid = c.execute("INSERT INTO attachment(guid,mime_type) VALUES(?,?)",(str(uuid.uuid4()),attach)).lastrowid
        c.execute("INSERT INTO message_attachment_join VALUES(?,?)",(mid,aid))
    return g

A="+19175550101"; a=chat(A,[A]); msg(a,A,"hey!",t(4)); msg(a,A,"you around this weekend? want to grab dinner",t(3), read=0)   # main, question
B="bob@example.com"; b=chat(B,[B]); msg(b,B,"sent the files",t(2)); msg(b,B,"thanks, got them",t(1),me=1)          # answered
D="+13475550103"; d=chat(D,[D]); msg(d,D,"how did the show go",t(6),me=0); g=msg(d,D,"so proud of you",t(5)); msg(d,D,"",t(5)+1000,me=1,assoc=2000,assoc_guid="p:0/"+g)  # you reacted
E="+16465550104"; e=chat(E,[E]); msg(e,E,"long message " + "x"*200 + " are you free tuesday?",t(9),ab=True)   # attributedBody long
S="72345"; s=chat(S,[S],svc="SMS"); msg(s,S,"Your verification code is 482910",t(1),svc="SMS")           # noise short code
U="+17185550106"; u=chat(U,[U]); msg(u,U,"hey it's Sam from the party, nice meeting you",t(2))              # unknown
U2="+12125550199"; u2=chat(U2,[U2],svc="SMS"); msg(u2,U2,"Your login code: 991234",t(1),svc="SMS")   # unknown + code => noise
G=["+19175550101","+16465550104","+15555550107"]; gc=chat("chat123456",G,style=43,name="Brunch crew"); msg(gc,G[0],"brunch sunday?",t(1)); msg(gc,G[2],"im in",t(0,5))  # group
GI="+15555550108"; gi=chat(GI,[GI]); msg(gi,GI,"where should we meet",t(3),me=1); msg(gi,GI,"lol",t(2))   # wrapped (ack)
H="+15555550109"; h1=chat(H,[H]); msg(h1,H,"see you then",t(8),me=1); h2=chat(H,[H],svc="SMS"); msg(h2,H,"running late, can we push to 8?",t(7),svc="SMS")  # dup merge
O="+15555550110"; o=chat(O,[O]); msg(o,O,"old message nobody cares about",t(45))   # outside window
I="+15555550111"; i=chat(I,[I]); msg(I and i,I,None,t(0,3),attach="image/jpeg")   # photo
J="+15555550112"; j=chat(J,[J]); msg(j,J,"call me when you can",t(2))   # will snooze
K="+15555550113"; k=chat(K,[K]); msg(k,K,"ok see you",t(3),me=1); msg(k,K,"",t(2))   # unsent blank -> ignored, last real is mine
L="+15555550114"; l=chat(L,[L]); msg(l,L,"did you ever get back to me about the lease?",t(50)); msg(l,L,"bump",t(20)); msg(l,L,"Name changed",t(19),item=2)  # before window, waiting 50 days
M="+15555550115"; m=chat(M,[M]); msg(m,M,"hi",t(20)); msg(m,M,"",t(19),me=1,assoc=3000,assoc_guid="p:0/zzz")  # removal tapback by me -> still waiting
c.commit(); c.close()

ab = root+"/AB/Sources/ABC-123/AddressBook-v22.abcddb"
if os.path.exists(ab): os.remove(ab)
x = sqlite3.connect(ab)
x.executescript("""CREATE TABLE ZABCDRECORD (Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME VARCHAR, ZLASTNAME VARCHAR, ZNICKNAME VARCHAR, ZORGANIZATION VARCHAR);
CREATE TABLE ZABCDPHONENUMBER (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZFULLNUMBER VARCHAR);
CREATE TABLE ZABCDEMAILADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZADDRESS VARCHAR, ZADDRESSNORMALIZED VARCHAR);""")
people=[(1,"Alice","Ng","(917) 555-0101",None),(2,"Bob","Ray",None,"bob@example.com"),(3,"Dana","Cho","347-555-0103",None),
 (4,"Eve","Park","+1 646 555 0104",None),(5,"Gio","Luna","555-555-0108",None),(6,"Hank","Moss","(555) 555-0109",None),
 (7,"Ivy","Stone","5555550111",None),(8,"Jay","Kim","+15555550112",None),(9,"Kai","Ford","+15555550113",None),
 (10,"Lena","Ortiz","+15555550114",None),(11,"Mo","Diaz","+15555550115",None),(12,None,None,None,None)]
for pk,f,l,ph,em in people:
    x.execute("INSERT INTO ZABCDRECORD VALUES(?,?,?,NULL,NULL)",(pk,f,l))
    if ph: x.execute("INSERT INTO ZABCDPHONENUMBER(ZOWNER,ZFULLNUMBER) VALUES(?,?)",(pk,ph))
    if em: x.execute("INSERT INTO ZABCDEMAILADDRESS(ZOWNER,ZADDRESS,ZADDRESSNORMALIZED) VALUES(?,?,?)",(pk,em.title(),em))
x.commit(); x.close()
print("ok")
