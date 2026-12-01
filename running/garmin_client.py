"""Read-only Personal API surface; endpoints pending verification with real key.
Token contract: official garmin/connect-personal-api-python (Authorization: ApiKey <key>)
first, fallback to legacy indaco/garmin-personal-mcp (ApiKey: <key> header, Accept
application/json) on 400/404/405. Never follows redirects; key only sent to the fixed
Garmin token endpoints.
"""
import base64
import json
import os
import re
import time
from datetime import date
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError

# China-region Personal API by default; override with GARMIN_API_BASE_URL
# (global host: https://personal.connectapi.garmin.com)
BASE = os.environ.get('GARMIN_API_BASE_URL', 'https://personal.connectapi.garmin.cn').rstrip('/')
# Official SDK contract (garmin/connect-personal-api-python src/garmin_personal_api/constants.py)
TOKEN_PATH = '/personalapitoken-service/personal-api/personal-api-key/token'
# Legacy contract (indaco/garmin-personal-mcp src/api-client.ts); only success observed
# in the 2026-11-22 China-region probe when the official path was rejected.
TOKEN_PATH_LEGACY = '/personalapitoken-service/personal-api-token'
ACTIVITIES_PATH = '/activitylist-service/activities/search/activities'
# 活动 FIT 下载（三连切片A）：契约参照 indaco/garmin-personal-mcp #fetchFit，待真实 key 实测。
ACTIVITY_FIT_PATH = '/download-service/files/activity/'
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
# 活动原始文件下载（参照实现 indaco/garmin-personal-mcp #fetchFit；端点待真实 key 实测）。
# 参照实现返回 zip 包裹的 FIT，解包在 garmin_api_fit.unwrap_garmin_fit（内存，不落盘）。
FIT_DOWNLOAD_PATH = '/download-service/files/activity/{activity_id}'
# 每日健康按指标分服务端点（三连切片C fix：睡眠/压力/Body Battery/HRV）。
# 契约以官方 garmin/connect-personal-api-python 源码 src/garmin_personal_api/client.py
# 端点常量为准（2026-11-27 web 逐指标核验，禁猜）；单日请求（stress/body_battery
# 用同日范围形式）。原 best-guess 路径 /wellness-service/wellness/dailySummary
# 实连 404（2026-11-27 探针证据），已废弃移除。
WELLNESS_SLEEP_PATH = '/sleep-service/sleep/dailySleep?date={date}'
WELLNESS_STRESS_PATH = '/usersummary-service/stats/stress/daily/{date}/{date}'
WELLNESS_BODY_BATTERY_PATH = ('/wellness-service/wellness/bodyBattery/reports/daily'
                              '?startDate={date}&endDate={date}')
WELLNESS_HRV_PATH = '/hrv-service/hrv/{date}'
WELLNESS_METRIC_PATHS = {
    'sleep': WELLNESS_SLEEP_PATH,
    'stress': WELLNESS_STRESS_PATH,
    'body_battery': WELLNESS_BODY_BATTERY_PATH,
    'hrv': WELLNESS_HRV_PATH,
}
# FIT 下载通道响应上限 10 MiB（与导入管线 MAX_FIT_BYTES 一致；JSON 通道的 5 MiB 上限不够）。
MAX_FIT_DOWNLOAD_BYTES = 10 * 1024 * 1024


def validate_key(key):
    # Official shape not confirmed: only validate header safety, never invent a prefix.
    if not isinstance(key,str) or not 1 <= len(key) <= 4096 or not re.fullmatch(r'[!-~]+',key):
        raise ValueError('key 须为无空白的可打印 ASCII；具体格式待真实 key 核验')
    return key


def clean_activity_id(activity_id):
    """活动 ID：正整数（personal API activityId 为数值）；其余一律拒绝（路径注入防御）。"""
    if isinstance(activity_id, bool) or not isinstance(activity_id, (int, str)):
        raise ValueError('activity_id 须为正整数')
    if isinstance(activity_id, str):
        if not activity_id.isdigit() or len(activity_id) > 19:
            raise ValueError('activity_id 须为正整数')
        activity_id = int(activity_id)
    if activity_id <= 0:
        raise ValueError('activity_id 须为正整数')
    return activity_id


def jwt_exp(token):
    """Parse the exp claim from a JWT (second segment base64url-decoded, NOT verified).
    Returns float epoch seconds, or None when the token is not a decodable JWT with a
    numeric exp — parse failures never raise (fallback to 24h is the caller's job)."""
    parts = token.split('.')
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + '=' * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        exp = claims.get('exp') if isinstance(claims, dict) else None
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None
        return float(exp)
    except Exception:
        return None


class GarminError(Exception):
    def __init__(self, message='佳明请求失败（端点待真实 key 实测）', status=None):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_transport(method, url, headers):
    try:
        with build_opener(NoRedirect()).open(Request(url,method=method,headers=headers),timeout=20) as response:
            body = response.read(5*1024*1024+1)
            if len(body)>5*1024*1024:
                raise GarminError('佳明响应过大')
            return response.status,body
    except HTTPError as exc:
        # No body previews: upstream may echo secrets.
        return exc.code,b''


def http_fit_transport(method, url, headers):
    """FIT 下载通道：与 http_transport 同语义（不跟随重定向、错误不回显正文），
    响应上限 10 MiB（活动原始文件可达导入管线上限）。"""
    try:
        with build_opener(NoRedirect()).open(Request(url,method=method,headers=headers),timeout=30) as response:
            body = response.read(MAX_FIT_DOWNLOAD_BYTES+1)
            if len(body)>MAX_FIT_DOWNLOAD_BYTES:
                raise GarminError('佳明响应过大')
            return response.status,body
    except HTTPError as exc:
        return exc.code,b''


class GarminClient:
    def __init__(self,key,transport=None,fit_transport=None,sleep=time.sleep):
        self._key = validate_key(key)
        self._token = None
        self._expires = 0
        self.transport = transport or http_transport
        # FIT 下载通道：响应可达 10 MiB（JSON 通道的 5 MiB 上限不够）；预算计数同样覆盖。
        self.fit_transport = fit_transport or http_fit_transport
        self.sleep = sleep

    def set_count_call(self,fn):
        """Budget metering hook (autosync): every HTTP attempt counts 1 — including
        the legacy-fallback POST and 429/5xx retries, before the attempt is made.
        两条通道（JSON＋FIT 下载）都计数。"""
        transport = self.transport
        fit_transport = self.fit_transport
        def counted(method,url,headers):
            fn()
            return transport(method,url,headers)
        def counted_fit(method,url,headers):
            fn()
            return fit_transport(method,url,headers)
        self.transport = counted
        self.fit_transport = counted_fit

    def _request(self,method,path,headers,transport=None):
        transport = transport or self.transport
        for attempt in range(3):
            try:
                status,body = transport(method,BASE+path,headers)
            except Exception:
                raise GarminError('佳明网络请求失败；凭证与响应内容已隐藏') from None
            if status==429 or 500<=status<=599:
                if attempt<2:
                    self.sleep(2**attempt)
                    continue
            if status!=200:
                raise GarminError('佳明请求失败 HTTP '+str(status),status=status)
            return body
        raise GarminError()

    def _exchange_token(self):
        """Dual-path token exchange: official SDK path (Authorization: ApiKey <key>)
        first; on 400/404/405 fall back to the legacy path (ApiKey: <key> header,
        Accept application/json). GarminError only when both paths fail."""
        try:
            return self._request('POST',TOKEN_PATH,{'Authorization':'ApiKey '+self._key,'Accept':'*/*'})
        except GarminError as exc:
            if exc.status not in (400,404,405):
                raise
        return self._request('POST',TOKEN_PATH_LEGACY,{'ApiKey':self._key,'Accept':'application/json'})

    def test_key(self):
        body=self._exchange_token()
        try:
            text=body.decode('utf-8').strip()
            value=json.loads(text) if text.startswith(('{','"')) else text
            if isinstance(value,dict):
                token=value.get('access_token') or value.get('accessToken') or value.get('token')
                ttl=float(value.get('expires_in',value.get('expiresIn',86400)))
            else:
                token=value;ttl=86400
            validate_key(token)
            exp=jwt_exp(token)
            if exp is not None:
                # Official contract: the JWT exp claim is the expiry (more exact than
                # any expires_in hint); an already-expired token gets a 1s TTL so the
                # next call refreshes it instead of holding a dead token for an hour.
                ttl=max(exp-time.time(),1.0)
            elif not 0 < ttl <= 86400:
                ttl=3600
        except Exception:
            raise GarminError('佳明 token 响应格式未核验；响应内容已隐藏') from None
        self._token=token
        self._expires=time.monotonic()+max(ttl-60,1)

    def list_activities(self,start=0,limit=100):
        if not self._token or time.monotonic()>=self._expires:
            self.test_key()
        path=ACTIVITIES_PATH+'?start='+str(int(start))+'&limit='+str(min(max(int(limit),1),100))
        for attempt in range(2):
            try:
                body=self._request('GET',path,{'Authorization':'Bearer '+self._token,'Accept':'*/*'})
                break
            except GarminError as exc:
                if exc.status==401 and attempt==0:
                    self.test_key()
                else: raise
        try:
            rows=json.loads(body)
            if not isinstance(rows,list) or len(rows)>100 or not all(isinstance(r,dict) for r in rows):
                raise ValueError()
            return rows
        except Exception:
            raise GarminError('佳明活动响应结构待核验；响应内容已隐藏') from None

    def download_activity_fit(self,activity_id):
        """下载活动原始文件字节（切片A）。契约（参照实现 indaco/garmin-personal-mcp
        #fetchFit；端点待真实 key 实测）：GET /download-service/files/activity/{id}；
        参照实现返回 zip 包裹的 FIT，解包由调用方（garmin_api_fit.unwrap_garmin_fit）负责。
        401 → 刷新 token 重试一次；预算计数经 set_count_call 覆盖本通道。"""
        aid=clean_activity_id(activity_id)
        if not self._token or time.monotonic()>=self._expires:
            self.test_key()
        path=FIT_DOWNLOAD_PATH.format(activity_id=aid)
        for attempt in range(2):
            try:
                body=self._request('GET',path,{'Authorization':'Bearer ' +self._token,'Accept':'*/*'},
                                   transport=self.fit_transport)
                break
            except GarminError as exc:
                if exc.status==401 and attempt==0:
                    self.test_key()
                else: raise
        if not body or len(body)>MAX_FIT_DOWNLOAD_BYTES:
            raise GarminError('佳明 FIT 下载大小无效')
        return body

    def get_wellness_metric(self, metric, garmin_date):
        """拉取单日单指标健康数据（切片C fix：按指标分服务端点）。
        契约以官方 garmin/connect-personal-api-python 源码端点常量为准
        （WELLNESS_METRIC_PATHS，2026-11-27 web 逐指标核验）。
        返回原始解码 JSON（dict 或 list，不解析结构）；空响应（当日无数据，
        官方 client 对空响应返回 None 的语义）→ None。
        401 → 刷新 token 重试一次；预算计数经 set_count_call 覆盖本通道；
        错误不回显正文（沿用 GarminError 无 body preview 语义）。"""
        if metric not in WELLNESS_METRIC_PATHS:
            raise ValueError('未知健康指标: %s' % metric)
        if not isinstance(garmin_date, str):
            raise ValueError('garmin_date 须为 ISO 日期 YYYY-MM-DD')
        try:
            date.fromisoformat(garmin_date.strip())
        except Exception:
            raise ValueError('garmin_date 须为 ISO 日期 YYYY-MM-DD')
        if not self._token or time.monotonic() >= self._expires:
            self.test_key()
        path = WELLNESS_METRIC_PATHS[metric].format(date=garmin_date)
        for attempt in range(2):
            try:
                body = self._request('GET', path, {'Authorization': 'Bearer ' + self._token, 'Accept': '*/*'})
                break
            except GarminError as exc:
                if exc.status == 401 and attempt == 0:
                    self.test_key()
                else:
                    raise
        if not body:
            return None
        try:
            payload = json.loads(body)
        except Exception:
            raise GarminError('佳明健康响应非合法 JSON；响应内容已隐藏') from None
        if not isinstance(payload, (dict, list)):
            raise GarminError('佳明健康响应结构待核验；响应内容已隐藏') from None
        return payload


class DemoGarminClient:
    def test_key(self):
        return None

    def list_activities(self, start=0, limit=100):
        if start: return []
        return [dict(activityId='demo-1', startTimeGMT='2026-11-16 06:00:00',
                     activityType={'typeKey': 'running'}, distance=5000, duration=1800, averageHR=145)]

    def download_activity_fit(self, activity_id):
        # 演示模式无下载面（纵深防御：调用链在 demo 处已拦截，此处兜底）。
        raise GarminError('演示模式不支持 FIT 下载')

    def get_wellness_metric(self, metric, garmin_date):
        """演示模式：确定性合成单指标健康分片（非实测，UI 须标注「演示数据」）。
        合成官方响应形状（与实连探针核验的结构一致），经 parse_health_payload
        的显式映射归一为卡片字段；按日期＋指标派生稳定值，便于测试断言幂等/范围。"""
        if metric not in WELLNESS_METRIC_PATHS:
            raise ValueError('未知健康指标: %s' % metric)
        if not isinstance(garmin_date, str) or len(garmin_date) != 10:
            raise ValueError('garmin_date 须为 ISO 日期 YYYY-MM-DD')
        seed = sum(ord(ch) for ch in garmin_date) + sum(ord(ch) for ch in metric)
        return {
            'sleep': {'sleepTimeSeconds': (360 + (seed % 120)) * 60,
                      'deepSleepSeconds': (60 + (seed % 30)) * 60},
            'stress': [{'values': {'overallStressLevel': 20 + (seed % 40)}}],
            'body_battery': [{'bodyBatteryValuesArray': [[1700000000000, 40 + (seed % 50)]]}],
            'hrv': {'hrvReadings': [{'hrvValue': 40 + (seed % 40)}]},
        }[metric]
