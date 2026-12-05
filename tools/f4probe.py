import serial, struct, time, sys
def crc16(b):
    c=0xFFFF
    for x in b:
        c^=x
        for _ in range(8): c=(c>>1)^0xA001 if c&1 else c>>1
    return struct.pack('<H',c)
def read(s,addr,reg,n=1):
    req=struct.pack('>BBHH',addr,3,reg,n); req+=crc16(req)
    s.reset_input_buffer(); s.write(req)
    resp=s.read(5+2*n)
    if len(resp)<5: return None
    if resp[1]&0x80: return ('EXC',resp[2])
    if crc16(resp[:-2])!=resp[-2:]: return ('CRC',resp.hex())
    return list(struct.unpack('>'+'h'*n,resp[3:3+2*n]))
for baud in (9600,19200):
    with serial.Serial('/dev/ttyUSB0',baud,bytesize=8,parity='N',stopbits=1,timeout=0.5) as s:
        r=read(s,1,100)
        print(baud,'addr1 reg100 ->',r)
        if isinstance(r,list):
            for reg,name in [(100,'PV in1'),(101,'in1 err'),(102,'alarm1'),(106,'alarm2'),(103,'pwr1A'),(107,'pwr1B'),(200,'op mode'),(300,'SP1'),(606,'in1 decimals'),(901,'units 0F/1C'),(900,'pid units'),(4100,'profile'),(4101,'step')]+[(2000+10*i,f'DO{i+1} cond') for i in range(8)]+[(2001+10*i,f'DO{i+1} func') for i in range(8)]+[(201+i,f'DI{i+1}') for i in range(4)]:
                print(f'  {reg:5d} {name:14s} {read(s,1,reg)}'); time.sleep(0.05)
            break
