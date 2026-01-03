#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
import os
import time
import datetime
import logging
import getpass
import requests
import html5lib
import xml.etree.ElementTree
import pprint
import email.utils
from urllib.parse import urlparse, unquote, urlunparse, parse_qs

from .utils import (
    AttrDict, info, warn, error, debug, log_exception,
    HTTP_TIMEOUT, HTTP_RETRY_COUNT, HTTP_RETRY_DELAY, USER_AGENT,
    TOKEN_FILENAME, SKIP_MD5_FILE_EXT,
    GOG_HOME_URL, GOG_AUTH_URL, GOG_LOGIN_URL, GOG_TOKEN_URL,
    GOG_GALAXY_REDIRECT_URL, GOG_CLIENT_ID, GOG_SECRET,
    REPO_HOME_URL, NEW_RELEASE_URL,
    append_xml_extension_to_url_path
)

def input_timeout(*ignore):
    raise TimeoutError

def makeGitHubSession(authenticatedSession=False):
    gitSession = requests.Session()
    gitSession.headers={'User-Agent':USER_AGENT,'Accept':'application/vnd.github.v3+json'}
    return gitSession    
        
def makeGOGSession(loginSession=False):
    gogSession = requests.Session()
    if not loginSession:
        gogSession.token = load_token()
        try:
            gogSession.headers={'User-Agent':USER_AGENT,'Authorization':'Bearer ' + gogSession.token['access_token']}    
        except (KeyError, AttributeError): 
            error('failed to find valid token (Please login and retry)')
            sys.exit(1)
    return gogSession

def save_token(token):
    info('saving token...')
    try:
        with open(TOKEN_FILENAME, 'w', encoding='utf-8') as w:
            pprint.pprint(token, width=123, stream=w)
        info('saved token')
    except KeyboardInterrupt:
        with open(TOKEN_FILENAME, 'w', encoding='utf-8') as w:
            pprint.pprint(token, width=123, stream=w)
        info('saved token')            
        raise

def load_token(filepath=TOKEN_FILENAME):
    info('loading token...')
    try:
        with open(filepath, 'r', encoding='utf-8') as r:
            ad = r.read().replace('{', 'AttrDict(**{').replace('}', '})')
        return eval(ad)
    except IOError:
        return {}

def request(session, url, args=None, data=None, byte_range=None, stream=False):
    response = None
    retries = 0
    while retries <= HTTP_RETRY_COUNT:
        try:
            if args:
                response = session.get(url, params=args, timeout=HTTP_TIMEOUT, stream=stream)
            elif data:
                response = session.post(url, data=data, timeout=HTTP_TIMEOUT, stream=stream)
            elif byte_range:
                headers = {'Range': 'bytes=%d-%d' % byte_range}
                response = session.get(url, headers=headers, timeout=HTTP_TIMEOUT, stream=stream)
            else:
                response = session.get(url, timeout=HTTP_TIMEOUT, stream=stream)
            response.raise_for_status()
            return response
        except (requests.HTTPError, requests.ConnectionError) as e:
            if retries < HTTP_RETRY_COUNT:
                retries += 1
                if isinstance(e, requests.HTTPError) and e.response.status_code == 504:
                    debug('504 (Gateway Timeout) - waiting %ds and retrying...' % HTTP_RETRY_DELAY)
                elif isinstance(e, requests.HTTPError) and e.response.status_code == 502:
                    debug('502 (Bad Gateway) - waiting %ds and retrying...' % HTTP_RETRY_DELAY)    
                else:
                    debug('%s - waiting %ds and retrying...' % (e, HTTP_RETRY_DELAY))
                time.sleep(HTTP_RETRY_DELAY)
                continue
            else: 
                if isinstance(e, requests.HTTPError):
                    # Suppress traceback for common expected errors like 404
                    if e.response.status_code in (404, 403):
                        debug('HTTP %d for %s' % (e.response.status_code, url))
                    else:
                        try:
                            error_detail = e.response.text
                            log_exception('retry count exceeded. Response: %s' % error_detail)
                        except:
                            log_exception('retry count exceeded')
                else:
                    log_exception('retry count exceeded')
                raise

def request_head(session, url, args=None, data=None):
    response = None
    retries = 0
    while retries <= HTTP_RETRY_COUNT:
        try:
            if args:
                response = session.head(url, params=args, timeout=HTTP_TIMEOUT)
            else:
                 response = session.head(url, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            return response
        except (requests.HTTPError, requests.ConnectionError) as e:
            if retries < HTTP_RETRY_COUNT:
                retries += 1
                if isinstance(e, requests.HTTPError) and e.response.status_code == 504:
                    debug('504 (Gateway Timeout) - waiting %ds and retrying...' % HTTP_RETRY_DELAY)
                elif isinstance(e, requests.HTTPError) and e.response.status_code == 502:
                    debug('502 (Bad Gateway) - waiting %ds and retrying...' % HTTP_RETRY_DELAY)    
                else:
                    debug('%s - waiting %ds and retrying...' % (e, HTTP_RETRY_DELAY))    
                time.sleep(HTTP_RETRY_DELAY)
                continue
            else: 
                log_exception('retry count exceeded')
                raise

def fetch_chunk_tree(response, session):
    file_ext = os.path.splitext(urlparse(response.url).path)[1].lower()
    if file_ext not in SKIP_MD5_FILE_EXT:
        try:
            chunk_url = append_xml_extension_to_url_path(response.url)
            chunk_response = request(session, chunk_url)
            shelf_etree = xml.etree.ElementTree.fromstring(chunk_response.content)
            return  shelf_etree
        except requests.HTTPError as e:
            if e.response.status_code == 404:
                warn("no md5 data found for {}".format(chunk_url))
            else:
                warn("unexpected error fetching md5 data for {}".format(chunk_url))                
                debug("The handled exception was:")
                log_exception('')                
                debug("End exception report.")
            return None
        except xml.etree.ElementTree.ParseError:
            warn('xml parsing error occurred trying to get md5 data for {}'.format(chunk_url))
            debug("The handled exception was:")
            log_exception('')                
            debug("End exception report.")
            return None
        except requests.exceptions.ConnectionError as e:
            warn("unexpected connection error fetching md5 data for {}".format(chunk_url) + " This error may be temporary. Please retry in 24 hours.")
            debug("The handled exception was:")
            log_exception('')                
            debug("End exception report.")
            return None 
        except requests.exceptions.ContentDecodingError as e:
            warn("unexpected content decoding error fetching md5 data for {}".format(chunk_url) + " This error may be temporary. Please retry in 24 hours.")
            debug("The handled exception was:")
            log_exception('')                
            debug("End exception report.")
            return None 
    return None

def fetch_file_info(d, fetch_md5, save_md5_xml, updateSession):
   # fetch file name/size
    #try:
    response= request_head(updateSession, d.href)
    #except ContentDecodingError as e:
        #info('decoding failed because getting 0 bytes')
        #response = e.response

    d.gog_data.headers = AttrDict()
    d.gog_data.original_headers = AttrDict()
    for key in response.headers.keys():
        d.gog_data.original_headers[key] = response.headers[key]
    for key in d.gog_data.original_headers:
        d.gog_data.headers[key.lower()] = d.gog_data.original_headers[key]    
    d.name = unquote(urlparse(response.url).path.split('/')[-1])
    d.size = int(d.gog_data.headers['content-length'])

    # fetch file md5
    if fetch_md5:
        file_ext = os.path.splitext(urlparse(response.url).path)[1].lower()
        if file_ext not in SKIP_MD5_FILE_EXT:
            try:
                tmp_md5_url = append_xml_extension_to_url_path(response.url)
                md5_response = request(updateSession, tmp_md5_url)
                shelf_etree = xml.etree.ElementTree.fromstring(md5_response.content)
                d.gog_data.md5_xml = AttrDict()
                d.gog_data.md5_xml.tag = shelf_etree.tag
                for key in shelf_etree.attrib.keys():
                    d.gog_data.md5_xml[key] = shelf_etree.attrib.get(key)
                if (save_md5_xml):    
                    d.gog_data.md5_xml.text = md5_response.text
                d.md5 = shelf_etree.attrib['md5']
                d.raw_updated = shelf_etree.attrib['timestamp']
                d.updated = datetime.datetime.fromisoformat(d.raw_updated).replace(tzinfo=datetime.timezone.utc).isoformat()
            except requests.HTTPError as e:
                if e.response.status_code == 404:
                    warn("no md5 data found for {}".format(d.name))
                else:
                    warn("unexpected error fetching md5 data for {}".format(d.name))                
                debug("The handled exception was:")
                log_exception('')
                debug("End exception report.")
            except xml.etree.ElementTree.ParseError as e:
                warn('xml parsing error occurred trying to get md5 data for {}'.format(d.name))
                debug("The handled exception was:")
                log_exception('')                
                debug("End exception report.")
            except requests.exceptions.ConnectionError as e:
                warn("unexpected connection error fetching md5 data for {}".format(d.name) + " This error may be temporary. Please retry in 24 hours.")
                debug("The handled exception was:")
                log_exception('')                
                debug("End exception report.")
            except requests.exceptions.ContentDecodingError as e:
                warn("unexpected content decoding error fetching md5 data for {}".format(d.name) + " This error may be temporary. Please retry in 24 hours.")
                debug("The handled exception was:")
                log_exception('')                
                debug("End exception report.")
        else:
            d.md5_exempt = True
    if d.updated == None:
        d.raw_updated = d.gog_data.headers["last-modified"]
        d.updated = email.utils.parsedate_to_datetime(d.raw_updated).isoformat() #Standardize
