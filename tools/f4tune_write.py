import serial, struct, time, json, sys
def crc16(b):
    c=0xFFFF
    for x in b:
        c^=x
        for _ in range(8): c=(c>>1)^0xA001 if c&1 else c>>1
    return struct.pack('<H',c)
def rd(s,reg):
    q=struct.pack('>BBHH',1,3,reg,1); s.reset_input_buffer(); s.write(q+crc16(q)); time.sleep(0.01)
    r=s.read(7)
    if len(r)<7 or r[1]&0x80 or crc16(r[:-2])!=r[-2:]: raise IOError(f'read {reg} failed: {r.hex()}')
    return struct.unpack('>h',r[3:5])[0]
def wr(s,reg,val):
    q=struct.pack('>BBHh',1,6,reg,val); s.reset_input_buffer(); s.write(q+crc16(q)); time.sleep(0.01)
    r=s.read(8)
    if r[:6]!=q: raise IOError(f'write {reg}={val} not acknowledged: {r.hex()}')
NEW={550:30, 552:4, 554:21, 500:20}   # 1B PB 3.0C, 1B reset, 1B rate, 1A PB 2.0C
mode=sys.argv[1]
with serial.Serial('/dev/ttyUSB0',9600,timeout=0.4) as s:
    if mode=='apply':
        import os
        if os.path.exists('/home/thermal_chamber/thermal_chamber/data/f4_pid_original.json'):
            sys.exit('backup already exists; refusing to overwrite the factory values')
        orig={reg:rd(s,reg) for reg in NEW}
        json.dump({str(k):v for k,v in orig.items()},open('/home/thermal_chamber/thermal_chamber/data/f4_pid_original.json','w'),indent=1)
        print('saved original:',orig)
        for reg,val in NEW.items(): wr(s,reg,val)
    elif mode=='rollback':
        orig={int(k):v for k,v in json.load(open('/home/thermal_chamber/thermal_chamber/data/f4_pid_original.json')).items()}
        for reg,val in orig.items(): wr(s,reg,val)
    for reg in sorted(NEW): print(f'readback {reg}: {rd(s,reg)}')
