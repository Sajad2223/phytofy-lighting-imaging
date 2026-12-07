"""Offline PHYTOFY regression checks. Run: python3 tests/test_controller.py.
Requires Python 3.10+ and clang++; no board, network device, or credentials used.
Generated executables/files live in tmp/checks. Serial I/O and Wi-Fi are mocked.
CRC lookup data and golden frames come from OSRAM's MIT-licensed V1 reference,
revision bf072b775bae2ff18f7c8fddec134c4c29c21eac; license in phytofy_protocol.cpp.
"""
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "tmp/checks"
CHECK.mkdir(parents=True, exist_ok=True)

ARDUINO = r'''
#pragma once
#include <algorithm>
#include <cassert>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <type_traits>
#include <vector>
#include <functional>
class String {
 public:
  std::string value;
  String() = default;
  String(const char* s): value(s) {}
  String(std::string s): value(s) {}
  template<class T, typename std::enable_if<std::is_arithmetic<T>::value,int>::type = 0>
  String(T number): value(std::to_string(number)) {}
  size_t length() const { return value.length(); }
  char operator[](size_t i) const { return value[i]; }
  const char* c_str() const { return value.c_str(); }
  int indexOf(char c) const { auto i=value.find(c); return i==std::string::npos ? -1 : int(i); }
  String substring(int from, int to) const { return value.substr(from,to-from); }
  void trim() {
    auto begin=value.find_first_not_of(" \r\n\t");
    auto end=value.find_last_not_of(" \r\n\t");
    value=begin==std::string::npos ? "" : value.substr(begin,end-begin+1);
  }
  bool equalsIgnoreCase(const char* s) const {
    std::string a=value,b=s;
    std::transform(a.begin(),a.end(),a.begin(),::tolower);
    std::transform(b.begin(),b.end(),b.begin(),::tolower);
    return a==b;
  }
  void reserve(size_t n) { value.reserve(n); }
  String& operator+=(const String& s) { value+=s.value; return *this; }
  friend String operator+(String a,const String& b) { a+=b; return a; }
  friend bool operator==(const String& a,const String& b) { return a.value==b.value; }
};
constexpr int LOW=0,HIGH=1,OUTPUT=1,SERIAL_8N1=0x800001c;
inline uint32_t fakeTime=0;
inline int highWrites=0;
inline int directionLevel=-1;
inline bool pinConfigured=false;
inline void pinMode(int, int) { pinConfigured=true; }
inline void digitalWrite(int, int value) { assert(pinConfigured); directionLevel=value; highWrites+=value==HIGH; }
inline uint32_t millis() { return fakeTime; }
inline void delay(uint32_t value) { fakeTime+=value; }
inline void delayMicroseconds(uint32_t) {}
class HardwareSerial {
 public:
  int number; bool ready=false; size_t writes=0;
  uint32_t baud=0,format=0; int rx=-1,tx=-1;
  std::string log;
  explicit HardwareSerial(int n):number(n) {}
  void begin(uint32_t b,uint32_t f=0,int r=-1,int t=-1) { ready=true;baud=b;format=f;rx=r;tx=t; }
  explicit operator bool() const { return ready; }
  std::function<size_t(const uint8_t*,size_t)> onWrite;
  size_t setRxBufferSize(size_t n) { return n; }
  size_t write(const uint8_t* data,size_t n) { assert(directionLevel==HIGH); size_t used=onWrite ? onWrite(data,n) : n; writes+=used; return used; }
  void flush(bool txOnly) { assert(txOnly && directionLevel==HIGH); }
  std::vector<uint8_t> incoming;
  int available() { return int(incoming.size()); }
  int read() { if(incoming.empty()) return -1; int b=incoming.front(); incoming.erase(incoming.begin()); return b; }
  void println(const char* s) { log+=std::string(s)+"\n"; }
  template<class... T> void printf(const char* format,T... values) {
    char buffer[1024]; snprintf(buffer,sizeof(buffer),format,values...); log+=buffer;
  }
};
inline HardwareSerial Serial(0);
'''

WIFI = r'''
#pragma once
#include "Arduino.h"
constexpr int WL_CONNECTED=3,WIFI_STA=1;
struct IP { uint8_t operator[](size_t i) const { const uint8_t b[]={192,0,2,10}; return b[i]; } String toString() const { return "192.0.2.10"; } };
struct FakeWiFi {
  int state=0,retries=0,begins=0;
  int status() { return state; }
  IP localIP() { return {}; }
  void persistent(bool) {}
  void mode(int) {}
  void setAutoReconnect(bool) {}
  void begin(const char*,const char*) { ++begins; }
  void reconnect() { ++retries; }
};
inline FakeWiFi WiFi;
'''

WEB = r'''
#pragma once
#include "Arduino.h"
#include <functional>
#include <map>
constexpr int HTTP_GET=1,HTTP_POST=2;
class WebServer {
 public:
  std::vector<std::pair<String,String>> fields;
  std::map<std::string,String> headers,responseHeaders;
  String path="/api/lamp",body;
  int code=0,starts=0;
  std::function<void()> notFound;
  explicit WebServer(uint16_t) {}
  String header(const char* key) { return headers[key]; }
  int args() { return int(fields.size()); }
  bool hasArg(const char* key) { for(auto p:fields) if(p.first==key) return true; return false; }
  String arg(const char* key) { for(auto p:fields) if(p.first==key) return p.second; return ""; }
  void sendHeader(const char* key,const String& value) { responseHeaders[key]=value; }
  void send(int c,const char*,const String& b) { code=c; body=b; }
  String uri() { return path; }
  void collectHeaders(const char**,size_t) {}
  template<class T> void on(const char*,int,T) {}
  template<class T> void onNotFound(T fn) { notFound=fn; }
  void begin() { ++starts; }
  void handleClient() {}
};
'''

CRC_HI = '00c1814001c0804101c0804100c1814001c0804100c1814000c1814001c0804101c0804100c1814000c1814001c0804100c1814001c0804101c0804100c1814001c0804100c1814000c1814001c0804100c1814001c0804101c0804100c1814000c1814001c0804101c0804100c1814001c0804100c1814000c1814001c0804101c0804100c1814000c1814001c0804100c1814001c0804101c0804100c1814000c1814001c0804101c0804100c1814001c0804100c1814000c1814001c0804100c1814001c0804101c0804100c1814001c0804100c1814000c1814001c0804101c0804100c1814000c1814001c0804100c1814001c0804101c0804100c18140'
CRC_LO = '00c0c101c30302c2c60607c705c5c404cc0c0dcd0fcfce0e0acacb0bc90908c8d81819d91bdbda1a1ededf1fdd1d1cdc14d4d515d71716d6d21213d311d1d010f03031f133f3f23236f6f737f53534f43cfcfd3dff3f3efefa3a3bfb39f9f83828e8e929eb2b2aeaee2e2fef2dedec2ce42425e527e7e62622e2e323e12120e0a06061a163a3a26266a6a767a56564a46cacad6daf6f6eaeaa6a6bab69a9a86878b8b979bb7b7ababe7e7fbf7dbdbc7cb47475b577b7b67672b2b373b17170b0509091519353529296565797559594549c5c5d9d5f9f9e5e5a9a9b5b99595898884849894b8b8a4a4e8e8f4f8d4d4c8c44848545874746868242438341818040'

GOLDEN = {'discover': 'c000020a0100000000030108b2', 'assign': 'c000020a0200000000042b8e03000167ab', 'address': 'c000020a0300000000052b8e0300eee6', 'info': 'c000020a040000000109f09e', 'verify': 'c000020a0500000000052b8e0300f106', 'stop': 'c000020a0600000001141b5f', 'levels': 'c000020a07000000010c0300000000140000000a0000001e000000050000000f0000005ca2', 'read': 'c000020a08000000010d0369ff'}

TEST = r'''
#include <climits>
#include <iostream>
#include "phytofy_esp32.ino"
#include "reference.h"

using Phytofy::Result;
using Bytes = std::vector<uint8_t>;
uint32_t ref32(const uint8_t* p) {
  return uint32_t(p[0]) | uint32_t(p[1])<<8 | uint32_t(p[2])<<16 | uint32_t(p[3])<<24;
}
void append32(Bytes& bytes,uint32_t value) {
  for(int i=0;i<4;++i) bytes.push_back(uint8_t(value>>(8*i)));
}
void appendCRC(Bytes& bytes) {
  uint8_t hi=255,lo=255;
  for(uint8_t b:bytes) { int i=hi^b; hi=lo^RefHi[i]; lo=RefLo[i]; }
  bytes.push_back(lo); bytes.push_back(hi);  // Reference return value, little-endian.
}
std::string hex(const Bytes& bytes) {
  std::string s; char word[3];
  for(auto b:bytes) { snprintf(word,sizeof(word),"%02x",b); s+=word; }
  return s;
}
struct Device {
  uint32_t serial;
  uint8_t address;
  uint8_t config=3;
  uint32_t values[6]={};
};
std::vector<Device> devices;
std::vector<Bytes> frames;
std::vector<uint32_t> sendTimes;
int dropFc=-1,corruptFc=-1,nackFc=-1,wrongHeader=-1;
bool shortWrite=false,legacyRead=false,mismatch=false,irradiance=false,wrongIdentity=false,noisy=false;
void clearFaults() {
  dropFc=corruptFc=nackFc=wrongHeader=-1;
  shortWrite=legacyRead=mismatch=irradiance=wrongIdentity=noisy=false;
  Rs485.incoming.clear(); frames.clear(); sendTimes.clear();
}
void queueReply(const uint8_t* request,uint8_t address,Bytes payload) {
  Bytes response(request,request+10); response[8]=address;
  if(wrongHeader>=0) ++response[wrongHeader];
  response.insert(response.end(),payload.begin(),payload.end());
  appendCRC(response);
  if(request[9]==corruptFc) response.back()^=1;
  if(noisy) {
    Rs485.incoming.insert(Rs485.incoming.end(),80,0xA7);
    Bytes stale=response; ++stale[4]; stale.resize(stale.size()-2); appendCRC(stale);
    Rs485.incoming.insert(Rs485.incoming.end(),stale.begin(),stale.end());
    Bytes corrupt=response; corrupt.back()^=1;
    Rs485.incoming.insert(Rs485.incoming.end(),corrupt.begin(),corrupt.end());
  }
  Rs485.incoming.insert(Rs485.incoming.end(),response.begin(),response.end());
}
size_t deviceWrite(const uint8_t* request,size_t length) {
  frames.emplace_back(request,request+length); sendTimes.push_back(millis());
  if(shortWrite) return length-1;
  assert(length>=12);
  Bytes check(request,request+length-2); appendCRC(check);
  assert(check==frames.back());
  int fc=request[9];
  assert(fc==3 || fc==4 || fc==5 || fc==9 || fc==12 || fc==13 || fc==20);
  if(fc==dropFc) return length;
  for(auto& device:devices) {
    uint8_t replyAddress=device.address;
    if(request[8] && request[8]!=device.address) continue;
    Bytes payload;
    if(fc==3) {
      assert(length==13 && request[10]==1 && request[8]==0);
      append32(payload,device.serial);
    } else if(fc==4) {
      assert(length==17 && request[8]==0);
      if(ref32(request+10)!=device.serial) continue;
      if(fc!=nackFc) device.address=request[14];
      payload={1};  // ACK deliberately uses OLD address; FC5 must verify assignment.
    } else if(fc==5) {
      assert(length==16 && request[8]==0);
      if(ref32(request+10)!=device.serial) continue;
      payload={device.address};
      append32(payload,device.serial+(wrongIdentity ? 1 : 0));
    } else if(fc==9) {
      assert(length==12);
      append32(payload,1008); append32(payload,1); payload.resize(32);
    } else if(fc==20) {
      assert(length==12);
      payload={1};
    } else if(fc==12) {
      assert(length==37 && request[10]==3 && request[8]>=1 && request[8]<=247);
      device.config=request[10];
      unsigned sum=0;
      for(int i=0;i<6;++i) { device.values[i]=ref32(request+11+4*i); sum+=device.values[i]; }
      assert(sum<300);
      continue;  // No ACK exists for FC12.
    } else if(fc==13) {
      assert(length==12 || (length==13 && request[10]==3));
      if(legacyRead && length!=12) continue;
      payload={uint8_t(irradiance ? 7 : device.config)};
      for(int i=0;i<6;++i) append32(payload,device.values[i]+(mismatch && i==0 ? 1 : 0));
    }
    if(fc==nackFc) payload={0,1};
    queueReply(request,replyAddress,payload);
  }
  return length;
}
size_t fragmentedRead(uint8_t* bytes,size_t capacity,uint32_t timeout) {
  return readRs485Bytes(bytes,std::min(capacity,size_t(3)),timeout);
}
int sentCount(int fc) {
  int count=0; for(const auto& frame:frames) if(frame[9]==fc) ++count; return count;
}
void form(std::initializer_list<std::pair<String,String>> fields) {
  server.fields=fields;
  server.headers["Content-Type"]="application/x-www-form-urlencoded";
  server.headers["X-API-Key"]=Config::API_KEY;
}
void validForm() {
  form({{"lamp_id","1"},{"uv","0"},{"blue","20"},{"green","10"},
        {"red","30"},{"far_red","5"},{"white","15"}});
}
void bind(int id,uint32_t serial,int address) {
  form({{"lamp_id",String(id)},{"serial",String(serial)},{"address",String(address)}});
  handleCommission();
}
void testValidation() {
  for(int channel=0;channel<6;++channel) for(int bad:{INT_MIN,-1,101,INT_MAX}) {
    int v[6]={}; v[channel]=bad;
    assert(setLampChannels(1,v[0],v[1],v[2],v[3],v[4],v[5])==Result::InvalidInput);
  }
  assert(!Phytofy::channelsValid({100,100,100,0,0,0}));
  assert(!Phytofy::channelsValid({100,100,100,100,100,100}));
  assert(Phytofy::channelsValid({100,100,99,0,0,0}));
  assert(Phytofy::channelsValid({0,0,0,0,0,0}));
  assert(setLampChannels(0,0,0,0,0,0,0)==Result::InvalidInput);
  assert(setLampChannels(7,0,0,0,0,0,0)==Result::InvalidInput);
  for(int field=0;field<7;++field) {
    for(const char* bad:{"","-1","+1","101","1.5","abc","4294967296","99999999999999999"}) {
      validForm(); server.fields[field].second=bad; handleSetLamp(); assert(server.code==400);
    }
    validForm(); server.fields.erase(server.fields.begin()+field); handleSetLamp(); assert(server.code==400);
    validForm(); server.fields.push_back(server.fields[field]); handleSetLamp(); assert(server.code==400);
  }
  validForm(); server.fields[6].first="extra"; handleSetLamp(); assert(server.code==400);
  validForm(); server.fields[6].first="uv"; handleSetLamp(); assert(server.code==400);
  validForm(); server.headers["Content-Type"]="application/json"; handleSetLamp(); assert(server.code==415);
  validForm(); server.fields[1].second="100"; server.fields[2].second="100";
  server.fields[3].second="100"; handleSetLamp(); assert(server.code==400);
  bind(1,0,1); assert(server.code==400);
  form({{"lamp_id","1"},{"serial","4294967296"},{"address","1"}}); handleCommission(); assert(server.code==400);
  form({{"lamp_id","1"},{"serial","-1"},{"address","1"}}); handleCommission(); assert(server.code==400);
  bind(0,233003,1); assert(server.code==400);
  bind(1,233003,0); assert(server.code==400);
  bind(1,233003,248); assert(server.code==400);
  form({{"unexpected","1"}}); handleDiscover(); assert(server.code==400);
  form({{"lamp_id","7"}}); handleReadLamp(); assert(server.code==400);
  form({{"lamp_id","1"},{"lamp_id","1"}}); handleReadLamp(); assert(server.code==400);
  uint32_t value=0;
  assert(parseWholeNumber("4294967295",UINT32_MAX,value) && value==UINT32_MAX);
  assert(!parseWholeNumber("4294967296",UINT32_MAX,value));
  assert(!parseWholeNumber("00000000001",UINT32_MAX,value));
  assert(txBytes==0);
}
int main() {
  setup(); Rs485.onWrite=deviceWrite;
  assert(Rs485.number==2 && Rs485.baud==921600 && Rs485.format==SERIAL_8N1);
  assert(Rs485.rx==16 && Rs485.tx==17 && directionLevel==LOW && highWrites==0 && txBytes==0);
  form({}); handleStatus(); assert(server.code==200); std::cout<<server.body.c_str()<<"\n";
  testValidation();
  // Every operation checks authentication before any bus traffic.
  server.headers["X-API-Key"]="wrong";
  for(auto handler:{handleStatus,handleRs485Status,handleSetLamp,handleDiscover,handleCommission,handleReadLamp}) {
    handler(); assert(server.code==401 && txBytes==0);
  }
  server.headers["X-API-Key"]=Config::API_KEY;
  if(!transmissionAllowed()) {
    auto expected=Config::DRY_RUN ? Result::DryRun : Result::TransmissionDisabled;
    for(int id=1;id<=6;++id) assert(setLampChannels(id,id,0,100,20,80,0)==expected);
    validForm(); handleSetLamp(); assert(server.code==(Config::DRY_RUN ? 200 : 503));
    std::cout<<server.body.c_str()<<"\n";
    form({}); handleDiscover(); assert(server.code==(Config::DRY_RUN ? 200 : 503));
    bind(1,233003,1); assert(server.code==(Config::DRY_RUN ? 200 : 503));
    assert(!lamps[0].ready);
    form({{"lamp_id","1"}}); handleReadLamp(); assert(server.code==(Config::DRY_RUN ? 200 : 503));
    uint8_t b=0; assert(!sendRs485Frame(&b,1) && readRs485Bytes(&b,1,1)==0);
    assert(highWrites==0 && txBytes==0 && frames.empty());
  } else {
    // One lamp can be commissioned while the other five local slots are empty.
    validForm(); handleSetLamp(); assert(server.code==409 && txBytes==0);
    devices={{233003,255}};
    bind(1,233003,1); assert(server.code==200 && lamps[0].ready && !addressMapComplete());
    assert(lamps[0].info.firmware==1008 && lamps[0].info.hardware==1);
    validForm(); handleSetLamp(); assert(server.code==200);
    assert(lastRequests[0].result==Result::Applied && lastReadbacks[0].state.channels.red==30);
    assert(frames.size()==8);
    for(size_t i=0;i<8;++i) assert(hex(frames[i])==Golden[i]);
    for(size_t i=1;i<sendTimes.size();++i) assert(uint32_t(sendTimes[i]-sendTimes[i-1])>=50);
    std::cout<<server.body.c_str()<<"\n";
    for(int i=2;i<=6;++i) devices.push_back({uint32_t(233002+i),255});
    for(int i=2;i<=6;++i) { bind(i,233002+i,i); assert(server.code==200); }
    assert(addressMapComplete());
    for(int id=1;id<=6;++id) {
      assert(setLampChannels(id,0,id*10,0,0,0,0)==Result::Applied);
      assert(devices[id-1].values[1]==uint32_t(id*10));
    }
    auto before=txBytes;
    bind(2,233003,2); assert(server.code==409 && txBytes==before);
    bind(2,233004,1); assert(server.code==409 && txBytes==before);
    Phytofy::LedState observed;
    clearFaults(); noisy=true;
    assert(Phytofy::applyChannels(233003,1,{0,20,10,30,5,15},observed,
                                  sendRs485Frame,fragmentedRead)==Result::Applied);
    assert(sentCount(12)==1 && observed.channels.white==15);
    // Any wrong header component, even with a valid CRC, is ignored.
    for(int offset:{0,4,8,9}) {
      clearFaults(); wrongHeader=offset;
      assert(Phytofy::readChannels(233003,1,observed,sendRs485Frame,readRs485Bytes)!=Result::Ok);
      assert(sentCount(12)==0 && sentCount(20)==0);
    }
    clearFaults(); wrongIdentity=true;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::InvalidReply && sentCount(20)==0);
    clearFaults(); devices[0].address=42;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::AddressConflict && sentCount(20)==0);
    devices[0].address=1;
    clearFaults(); nackFc=20;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::Rejected && sentCount(12)==0);
    clearFaults(); dropFc=20;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::Timeout && sentCount(12)==0);
    clearFaults(); corruptFc=13;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::InvalidReply && sentCount(12)==1 && sentCount(13)==1);
    clearFaults(); dropFc=13;
    validForm(); handleSetLamp(); assert(server.code==502 && sentCount(12)==1 && sentCount(13)==2);
    assert(server.body.value.find("\"lamp_confirmed\":false")!=std::string::npos);
    assert(server.body.value.find("\"transmitted\":true")!=std::string::npos);
    assert(!lastReadbacks[0].present);
    clearFaults(); legacyRead=true;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::Applied);
    assert(sentCount(12)==1 && sentCount(13)==2 && lastReadbacks[0].state.usedEmptyRequest);
    clearFaults(); mismatch=true;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::ReadbackMismatch);
    assert(lastReadbacks[0].present && lastReadbacks[0].state.channels.uv==1);
    clearFaults(); irradiance=true;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::InvalidReply);
    clearFaults(); shortWrite=true;
    assert(setLampChannels(1,0,20,10,30,5,15)==Result::CommunicationError && sentCount(12)==0);
    assert(directionLevel==LOW);
    clearFaults(); form({{"lamp_id","1"}}); handleReadLamp();
    assert(server.code==200 && sentCount(12)==0 && sentCount(20)==0);
    clearFaults(); devices[5].address=255; nackFc=4;
    bind(6,233008,6); assert(server.code==502 && !lamps[5].ready && sentCount(5)==0);
    clearFaults(); devices[5].address=1;
    Phytofy::FixtureInfo info;
    assert(Phytofy::commission(233003,1,info,sendRs485Frame,readRs485Bytes)==Result::AddressConflict);
    assert(sentCount(4)==0);
    clearFaults(); devices.push_back({233009,255});
    form({}); handleDiscover(); assert(server.code==502 && sentCount(3)==1);
    assert(server.body.value.find("too_many_fixtures")!=std::string::npos);
    clearFaults(); devices.clear();
    form({}); handleDiscover(); assert(server.code==502);
    // Deadlines remain bounded across millis() rollover.
    clearFaults(); fakeTime=UINT32_MAX-30;
    uint32_t start=millis();
    assert(Phytofy::readChannels(233003,1,observed,sendRs485Frame,readRs485Bytes)==Result::Timeout);
    assert(uint32_t(millis()-start)<=Config::REPLY_TIMEOUT_MS+51);
    clearFaults();
  }
  const auto previousTx=txBytes;
  WiFi.state=WL_CONNECTED; loop(); assert(server.starts==1);
  wifiConfigured=true; WiFi.state=0; fakeTime+=Config::WIFI_RETRY_MS+1; loop(); assert(WiFi.retries==1);
  WiFi.state=WL_CONNECTED; loop(); assert(server.starts==1 && txBytes==previousTx);
  // Capturing unsolicited bytes never transmits and retains only the last 64.
  rxBytes=0; recentRxCount=0; Rs485.incoming.clear();
  for(int i=0;i<80;++i) Rs485.incoming.push_back(uint8_t(i));
  uartReady=false; captureRs485Rx(); assert(rxBytes==0);
  uartReady=true; captureRs485Rx(); assert(rxBytes==64 && Rs485.available()==16);
  captureRs485Rx(); assert(rxBytes==80 && recentRx[0]==16 && recentRx[63]==79);
  form({}); handleRs485Status(); assert(server.code==200 && txBytes==previousTx);
  for(const char* path:{"/api/lamp","/api/discover","/api/commission","/api/rs485","/api/status"}) {
    server.path=path; server.notFound(); assert(server.code==405);
  }
  server.path="/other"; server.notFound(); assert(server.code==404);
  handleStatus(); assert(server.code==200); std::cout<<server.body.c_str()<<"\n";
  assert(directionLevel==LOW);
}
'''


def run_firmware_checks() -> None:
    """Compile the production sketch against fake I/O and independent CRC data."""
    for filename, source in (("Arduino.h", ARDUINO), ("WiFi.h", WIFI), ("WebServer.h", WEB)):
        (CHECK / filename).write_text(source)
    reference = "#pragma once\n"
    for name, value in (("RefHi", CRC_HI), ("RefLo", CRC_LO)):
        reference += f"const uint8_t {name}[]={{" + ",".join(str(b) for b in bytes.fromhex(value)) + "};\n"
    reference += "const char* Golden[]={" + ",".join(json.dumps(v) for v in GOLDEN.values()) + "};\n"
    (CHECK / "reference.h").write_text(reference)
    variants = ("default", "dry_all_flags", "blocked_enable", "blocked_serial", "blocked_wiring", "live")
    for variant in variants:
        folder = CHECK / variant
        folder.mkdir(exist_ok=True)
        # Never copy/read the user's secrets into a test executable.
        for source in (ROOT / "phytofy_esp32").iterdir():
            if source.suffix in (".ino", ".h", ".cpp") and source.name != "secrets.h":
                shutil.copy2(source, folder / source.name)
        config = (folder / "config.h").read_text()
        # Set each temporary test configuration explicitly. The user's actual
        # config.h may already have live mode enabled; never modify that file.
        flags = {"DRY_RUN": variant in ("default", "dry_all_flags"),
                 "ENABLE_LAMP_TRANSMISSION": variant != "default",
                 "SERIAL_SETTINGS_VERIFIED": variant != "default",
                 "WIRING_VERIFIED": variant != "default"}
        blocked = {"blocked_enable": "ENABLE_LAMP_TRANSMISSION", "blocked_serial": "SERIAL_SETTINGS_VERIFIED",
                   "blocked_wiring": "WIRING_VERIFIED"}.get(variant)
        if blocked:
            flags[blocked] = False
        for flag, enabled in flags.items():
            config, count = re.subn(rf"({flag}\s*=\s*)(?:true|false)(;)",
                                    rf"\g<1>{str(enabled).lower()}\g<2>", config)
            assert count == 1, flag
        (folder / "config.h").write_text(config)
        (folder / "test.cpp").write_text(TEST)
        command = ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                   "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                   '-DPHYTOFY_API_KEY="bench-test-key"', "-I", str(CHECK), "-I", str(folder),
                   str(folder / "test.cpp"), str(folder / "phytofy_protocol.cpp"), "-o", str(folder / "test")]
        subprocess.run(command, check=True, cwd=ROOT)
        output = subprocess.check_output([str(folder / "test")], text=True)
        (folder / "responses.jsonl").write_text(output)
        initial, reply, final = [json.loads(line) for line in output.splitlines()]
        assert initial["protocol_implemented"] and initial["tx_bytes"] == 0
        assert len(initial["lamps"]) == 6 and not initial["address_map_complete"]
        assert not final["physical_state_known"]
        if variant == "live":
            assert reply["result"] == "applied" and reply["lamp_confirmed"] and reply["transmitted"]
            assert reply["requested"] == reply["readback"]["levels"]
        else:
            assert final["tx_bytes"] == 0 and not final["transmission_allowed"]
            assert not reply["transmitted"] and not reply["lamp_confirmed"]
        print(f"PASS firmware: {variant}", flush=True)


CONNECTION_TEST = r"""
#include <iostream>
#include "connection_test.cpp"
#include "reference.h"
using Bytes=std::vector<uint8_t>;
int mode=0, calls=0;
uint8_t replyAddress=255;
void addReferenceCrc(Bytes& bytes) {
  uint8_t hi=255,lo=255;
  for(auto byte:bytes) { const int i=hi^byte; hi=lo^RefHi[i]; lo=RefLo[i]; }
  bytes.push_back(lo); bytes.push_back(hi);
}
int main() {
  setup();
  assert(LampBus.baud==921600 && LampBus.format==SERIAL_8N1);
  assert(LampBus.tx==17 && LampBus.rx==16 && Serial.baud==115200);
  LampBus.onWrite=[](const uint8_t* request,size_t length) {
    ++calls;
    assert(length==13 && request[8]==0 && request[9]==3 && request[10]==0);
    Bytes expected(request,request+11); addReferenceCrc(expected);
    assert(expected==Bytes(request,request+length));
    if(calls==1) {
      const uint8_t golden[]={0,0,0,0,1,0,0,0,0,3,0,0xD4,0x16};
      assert(Bytes(request,request+length)==Bytes(golden,golden+sizeof(golden)));
    }
    if(mode==4) return length-1;
    if(mode==3) return length;
    Bytes reply(request,request+10);
    reply[8]=replyAddress;
    // Synthetic serial 123456 in little-endian order.
    reply.insert(reply.end(),{0x40,0xE2,0x01,0x00});
    if(mode==2) ++reply[4];
    if(mode==6) ++reply[0];
    if(mode==7) ++reply[9];
    addReferenceCrc(reply);
    if(mode==1) reply.back()^=1;
    if(mode==8) reply.resize(8);
    if(mode==5) LampBus.incoming.insert(LampBus.incoming.end(),50,0xAC);
    LampBus.incoming.insert(LampBus.incoming.end(),reply.begin(),reply.end());
    return length;
  };
  for(int scenario=0;scenario<=8;++scenario) {
    mode=scenario; Serial.log.clear();
    const auto before=millis();
    loop();
    assert(uint32_t(millis()-before)>=CHECK_INTERVAL_MS && directionLevel==LOW);
    if(mode==0 || mode==5) {
      assert(Serial.log.find("CONNECTED | serial=123456 | address=255")!=std::string::npos);
    } else if(mode==4) assert(Serial.log.find("UART WRITE FAILED")!=std::string::npos);
    else assert(Serial.log.find("NO VALID REPLY")!=std::string::npos);
  }
  mode=0; replyAddress=7; Serial.log.clear(); loop();
  assert(Serial.log.find("address=7")!=std::string::npos);
  replyAddress=0; Serial.log.clear(); loop();
  assert(Serial.log.find("NO VALID REPLY")!=std::string::npos);
  mode=3; fakeTime=UINT32_MAX-10; auto start=millis(); loop();
  assert(uint32_t(millis()-start)==CHECK_INTERVAL_MS);
  // Model reset globals, then verify probing resumes without user interaction.
  requestNumber=0; mode=0; replyAddress=255; setup(); Serial.log.clear(); loop();
  assert(Serial.log.find("[1] CONNECTED")!=std::string::npos);
  assert(calls==13);
  LampBus.ready=false; Serial.log.clear(); loop();
  assert(calls==13 && Serial.log.find("UART NOT READY")!=std::string::npos);
}
"""


def run_connection_test_checks() -> None:
    """Check the standalone FC3 tester, including its automatic repeat loop."""
    folder = CHECK / "connection_test"
    folder.mkdir(exist_ok=True)
    shutil.copy2(ROOT / "phytofy_esp32/connection_test.cpp", folder / "connection_test.cpp")
    (folder / "test.cpp").write_text(CONNECTION_TEST)
    command = ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
               "-fsanitize=address,undefined", "-DPHYTOFY_CONNECTION_TEST",
               "-I", str(CHECK), "-I", str(folder), str(folder / "test.cpp"),
               "-o", str(folder / "test")]
    subprocess.run(command, check=True, cwd=ROOT)
    subprocess.run([str(folder / "test")], check=True, cwd=ROOT)
    print("PASS connection tester: reference FC3, replies/errors, repeat/reset, zero lighting writes", flush=True)


def run_python_checks() -> None:
    """Exercise the real Python library/CLI against a local HTTP server."""
    py_compile.compile(str(ROOT / "example.py"), cfile=str(CHECK / "example.pyc"), doraise=True)
    spec = importlib.util.spec_from_file_location("example", ROOT / "example.py")
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)

    class MockESP32(BaseHTTPRequestHandler):
        requests = []
        response_code = 200
        response_result = "dry_run"

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.respond(None)

        def do_POST(self):
            self.respond(parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()))

        def respond(self, fields):
            self.requests.append((self.path, fields, dict(self.headers)))
            payload = {"ok": self.response_code == 200, "result": self.response_result,
                       "transmitted": False, "lamp_confirmed": False}
            data = json.dumps(payload).encode()
            self.send_response(self.response_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockESP32)
    thread = threading.Thread(target=mock.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{mock.server_port}"
    try:
        assert client.request_json(base, "/api/status")["ok"]
        for lamp in range(1, 7):
            client.set_lamp_channels(base, lamp, 0, 100, 20, 30, 5, 0, api_key="test-key")
            path, fields, headers = MockESP32.requests[-1]
            assert path == "/api/lamp" and fields["lamp_id"] == [str(lamp)]
            assert fields["blue"] == ["100"] and fields["far_red"] == ["5"]
            assert headers["X-Api-Key"] == "test-key"
        client.discover_lamps(base)
        assert MockESP32.requests[-1][:2] == ("/api/discover", {})
        client.commission_lamp(base, 1, 233003, 1)
        assert MockESP32.requests[-1][1]["serial"] == ["233003"]
        client.read_lamp_channels(base, 1)
        assert MockESP32.requests[-1][0] == "/api/lamp?lamp_id=1"
        count = len(MockESP32.requests)
        invalid_calls = [(client.set_lamp_channels, (base, lamp, 0, 0, 0, 0, 0, 0))
                         for lamp in (0, 7, -1, True, 1.0, "1")]
        invalid_calls += [(client.set_lamp_channels, (base, 1, 100, 100, 100, 0, 0, 0))]
        for position in range(6):
            for bad in (-1, 101, True, 0.5, "10", float("nan"), float("inf")):
                values = [0] * 6
                values[position] = bad
                invalid_calls.append((client.set_lamp_channels, (base, 1, *values)))
        for serial, address in ((0, 1), (2**32, 1), (True, 1), (233003, 0), (233003, 248)):
            invalid_calls.append((client.commission_lamp, (base, 1, serial, address)))
        for fn, args in invalid_calls:
            try:
                fn(*args)
                raise AssertionError("Invalid input accepted")
            except ValueError:
                pass
        assert len(MockESP32.requests) == count
        for code in (400, 401, 409, 502, 503):
            MockESP32.response_code = code
            try:
                client.set_lamp_channels(base, 1, 0, 0, 0, 0, 0, 0)
                raise AssertionError("HTTP failure not propagated")
            except RuntimeError as error:
                assert str(code) in str(error)
        # A lost binding explains recovery without commissioning or retrying automatically.
        MockESP32.response_code = 409
        MockESP32.response_result = "not_commissioned"
        for path, fields in (("/api/lamp", {"lamp_id": 1}),
                             ("/api/lamp?lamp_id=1", None),
                             ("/api/commission", {"lamp_id": 1, "serial": 233003, "address": 1})):
            count = len(MockESP32.requests)
            try:
                client.request_json(base, path, fields)
                raise AssertionError("Missing binding accepted")
            except RuntimeError as error:
                message = str(error)
                assert "HTTP 409" in message and "not_commissioned" in message
                assert ("ESP32 restart" in message) == path.startswith("/api/lamp")
                if path.startswith("/api/lamp"):
                    assert "--commission --lamp ID --serial SERIAL --address ADDRESS" in message
            assert len(MockESP32.requests) == count + 1
        MockESP32.response_result = "dry_run"
        MockESP32.response_code = 200
        for options in ([], ["--discover"], ["--read", "--lamp", "1"],
                        ["--commission", "--lamp", "1", "--serial", "233003", "--address", "1"],
                        ["--lamp", "6", "--levels", "0", "100", "50", "0", "0", "0"]):
            completed = subprocess.run([sys.executable, str(ROOT / "example.py"), "--host", base, *options],
                                       text=True, capture_output=True, check=True)
            assert json.loads(completed.stdout)["ok"]
        for options in (["--read"], ["--discover", "--lamp", "1"], ["--serial", "233003"],
                        ["--commission", "--lamp", "1"], ["--read", "--lamp", "1", "--levels", *(["0"] * 6)],
                        ["--interactive"], ["--interactive", "--lamp", "1", "--levels", *(["0"] * 6)],
                        ["--interactive", "--lamp", "1", "--read"]):
            completed = subprocess.run([sys.executable, str(ROOT / "example.py"), "--host", base, *options],
                                       text=True, capture_output=True)
            assert completed.returncode != 0
        terminal_command = [sys.executable, str(ROOT / "example.py"), "--host", base,
                            "--interactive", "--lamp", "1"]
        MockESP32.requests.clear()
        completed = subprocess.run(terminal_command,
                                   input="set 0 0 0 0 0 10\nread\nlamp 2\noff\nstatus\nquit\n",
                                   text=True, capture_output=True, check=True,
                                   env={**os.environ, "PHYTOFY_API_KEY": "terminal-test-key"})
        assert len(MockESP32.requests) == 4
        assert MockESP32.requests[0][1] == {
            "lamp_id": ["1"], "uv": ["0"], "blue": ["0"], "green": ["0"],
            "red": ["0"], "far_red": ["0"], "white": ["10"]}
        assert MockESP32.requests[1][0] == "/api/lamp?lamp_id=1"
        assert MockESP32.requests[2][1]["lamp_id"] == ["2"]
        assert all(MockESP32.requests[2][1][name] == ["0"]
                   for name in ("uv", "blue", "green", "red", "far_red", "white"))
        assert MockESP32.requests[3][0] == "/api/status"
        assert all(request[2]["X-Api-Key"] == "terminal-test-key" for request in MockESP32.requests)
        assert '"lamp_confirmed": false' in completed.stdout
        assert '"result": "dry_run"' in completed.stdout
        assert "lamp 2>" in completed.stdout

        # Invalid input, help, selection, and session exit must never transmit.
        for commands in ("quit\n", "", "help\n\nlamp 6\nquit\n",
                         "set 0 0 0\nset 0 0 0 0 0 101\nset 100 100 100 0 0 0\n"
                         "set 0 0 0 0 0 -1\nset 0 0 0 0 0 1.5\nlamp 7\nlamp x\n"
                         "off extra\nunknown\nquit\n"):
            MockESP32.requests.clear()
            completed = subprocess.run(terminal_command, input=commands,
                                       text=True, capture_output=True, check=True)
            assert MockESP32.requests == []
            assert "No automatic off command was sent" in completed.stdout

        # A failed write is not retried; the next explicit read still runs.
        MockESP32.response_code = 502
        completed = subprocess.run(terminal_command, input="off\nread\nquit\n",
                                   text=True, capture_output=True, check=True)
        assert len(MockESP32.requests) == 2
        assert "HTTP 502" in completed.stdout and "No automatic retry" in completed.stdout
        assert MockESP32.requests[1][0] == "/api/lamp?lamp_id=1"
    finally:
        mock.shutdown()
        mock.server_close()
        thread.join()
    print("PASS Python client: commands, validation, API key, errors, CLI", flush=True)


def main() -> None:
    run_firmware_checks()
    run_connection_test_checks()
    run_python_checks()
    print("All offline checks passed; this does not establish physical lamp operation.")


if __name__ == "__main__":
    main()
