import serial, struct, time
def crc16(b):
    c=0xFFFF
    for x in b:
        c^=x
        for _ in range(8): c=(c>>1)^0xA001 if c&1 else c>>1
    return struct.pack('<H',c)
def rd(s,reg):
    q=struct.pack('>BBHH',1,3,reg,1); s.reset_input_buffer(); s.write(q+crc16(q)); time.sleep(0.01)
    r=s.read(7)
    if len(r)>=5 and r[1]&0x80: return f'EXC{r[2]}'
    if len(r)<7 or crc16(r[:-2])!=r[-2:]: return 'noreply'
    return struct.unpack('>h',r[3:5])[0]
regs=[(900,'PID units 0=US reset/rate 1=SI'),(700,'Out1A function 1heat 2cool'),(717,'Out1B function 0off 1heat 2cool'),
 (500,'1A prop band'),(501,'1A integral (0.01min)'),(502,'1A reset'),(503,'1A derivative'),(504,'1A rate'),(505,'1A dead band'),(506,'1A cycle time'),(507,'1A hysteresis'),(509,'1A cycle type 0burst 1fixed'),
 (550,'1B prop band'),(551,'1B integral'),(552,'1B reset'),(553,'1B derivative'),(554,'1B rate'),(555,'1B dead band'),(556,'1B cycle time'),(557,'1B hysteresis'),(559,'1B cycle type'),
 (715,'1A low pwr limit'),(714,'1A high pwr limit'),(732,'1B low pwr limit'),(731,'1B high pwr limit'),
 (2071,'DO8 function'),(2072,'compressor on %pwr'),(2073,'compressor off %pwr'),(2074,'compressor on delay'),(2075,'compressor off delay'),
 (305,'autotune ch1 (0 off)'),(304,'autotune SP'),(1306,'autotune lockout'),(100,'PV'),(300,'SP'),(103,'pwr1A'),(107,'pwr1B'),(2070,'DO8 cond (compressor)')]
with serial.Serial('/dev/ttyUSB0',9600,timeout=0.4) as s:
    for reg,name in regs: print(f'{reg:5d} {name:34s} {rd(s,reg)}')
