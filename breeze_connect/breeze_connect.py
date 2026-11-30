import socketio
import json
import requests
import base64
from datetime import datetime
from hashlib import sha256
import csv
from io import BytesIO
from zipfile import ZipFile
from urllib.request import urlopen
import pandas as pd
import os
import sys
import logging
import requests
import io
import csv


dirs = os.path.dirname(os.path.abspath(__file__))

sys.path.insert(1,dirs)
import config
import socket

log_folder = "logs"
if not os.path.exists(log_folder):
    os.makedirs(log_folder)
    
requests.packages.urllib3.util.connection.HAS_IPV6 = False

resp = urlopen(config.SECURITY_MASTER_URL)
zip = ZipFile(BytesIO(resp.read()))
api_endpoint = config.APIEndPoint
resp_message = config.ResponseMessage
except_message = config.ExceptionMessage
req_type = config.APIRequestType
# logger = logging.getLogger('engineio.client')
# logger.propagate = False
# logger.setLevel(logging.CRITICAL)

api_logger = logging.getLogger('APILogger')
api_logger.setLevel(logging.INFO)
api_logger.setLevel(logging.ERROR)
api_logger.setLevel(logging.DEBUG)
api_handler = logging.FileHandler(f'{log_folder}/apiLogs.log')
api_handler.setFormatter(logging.Formatter('%(asctime)s - %(message)s'))
api_logger.addHandler(api_handler)

websocket_logger = logging.getLogger('WebsocketLogger')
websocket_logger.setLevel(logging.INFO)
websocket_logger.setLevel(logging.ERROR)
websocket_logger.setLevel(logging.DEBUG)
websocket_handler = logging.FileHandler(f'{log_folder}/websocketLogs.log')
websocket_handler.setFormatter(logging.Formatter('%(asctime)s - %(message)s'))
websocket_logger.addHandler(websocket_handler)

class SocketEventBreeze(socketio.ClientNamespace):
    
    def __init__(self, namespace, breeze_instance):
        super().__init__(namespace)
        self.breeze = breeze_instance
        self.sio = socketio.Client()
        self.tokenlist = set()
        self.ohlcstate = set()
        self.authentication = True

    def my_connect_error(self,error):
        self.authentication = False

    def connect(self,hostname,is_ohlc_stream = False,strategy_flag = False):
        try:
            auth = {"user": self.breeze.user_id, "token": self.breeze.session_key}
            if is_ohlc_stream:
                self.sio.connect(hostname,socketio_path='ohlcvstream' ,headers={"User-Agent": "python-socketio[client]/socket"},auth=auth,transports="websocket", wait_timeout=3)
            else:
                self.sio.connect(hostname, headers={"User-Agent": "python-socketio[client]/socket"},auth=auth,transports="websocket", wait_timeout=3)
            self.sio.on("connect_error", self.my_connect_error)
        except Exception as e:
            if self.sio.connected:
                pass
            else:
                if hostname == config.LIVE_OHLC_STREAM_URL:
                    raise Exception(except_message.OHLC_SOCKET_CONNECTION_DISCONNECTED.value)
                elif hostname == config.LIVE_STREAM_URL:
                    raise Exception(except_message.LIVESTREAM_SOCKET_CONNECTION_DISCONNECTED.value)
                else:
                    raise Exception(except_message.ORDERNOTIFY_SOCKET_CONNECTION_DISCONNECTED.value)            

    def on_disconnect(self):
        self.sio.emit("disconnect", "transport close")
        
    def notify(self):
        self.sio.on('order', self.on_message)
    
    def on_message(self, data):
        data = self.breeze.parse_data(data)
        if 'symbol' in data and data['symbol'] != None and len(data['symbol'])>0:
            data.update(self.breeze.get_data_from_stock_token_value(data['symbol']))
        if(self.breeze.on_ticks!=None):
            self.breeze.on_ticks(data)
        if(self.breeze.on_ticks2!=None):
            self.breeze.on_ticks2(data)

    def on_ohlc_stream(self,data):
        data = self.breeze.parse_ohlc_data(data)
        self.breeze.on_ticks(data)

    def rewatchohlc(self):
        if(len(self.ohlcstate) > 0):
            for room,channel in self.ohlcstate:
                self.sio.emit('join',room)
                self.sio.on(channel, self.on_ohlc_stream)
    
    def watch_stream_data(self,data,channel):
        try:
            if self.sio.connected:
                if((data,channel) not in self.ohlcstate):
                    self.ohlcstate.add((data,channel))
                self.sio.emit('join', data)
                self.sio.on(channel, self.on_ohlc_stream)
                self.sio.on('connect',self.rewatchohlc)
            else:
                raise Exception(except_message.OHLC_SOCKET_CONNECTION_DISCONNECTED.value)
        except Exception as e:
            raise Exception(except_message.OHLC_SOCKET_CONNECTION_DISCONNECTED.value)

    def rewatch(self):
        self.notify()
        if(len(self.tokenlist) > 0):    
            self.sio.emit('join', list(self.tokenlist))
            self.sio.on('stock', self.on_message)

    def watch(self, data):
        try:
            if self.sio.connected:
                if isinstance(data, list):
                    for entry in data:   
                        self.tokenlist.add(entry)
                else:
                    self.tokenlist.add(data)

                self.sio.emit('join', data)
                self.sio.on('stock', self.on_message)
                self.sio.on('connect',self.rewatch)
            else:
                raise Exception(except_message.LIVESTREAM_SOCKET_CONNECTION_DISCONNECTED.value)
        except Exception as e:
            raise Exception(except_message.LIVESTREAM_SOCKET_CONNECTION_DISCONNECTED.value)
        
    def unwatch(self, data):
        if isinstance(data, list):
            for entry in data:
                if(entry in self.tokenlist):
                    self.tokenlist.discard(entry)
        else:
            if(data in self.tokenlist):
                self.tokenlist.discard(data)

        if(len(self.ohlcstate) > 0): 
            to_be_removed = set()
            for room,channel in self.ohlcstate:
                if(room == data):
                    to_be_removed.add((room,channel))
            
            for room,channel in to_be_removed:
                self.ohlcstate.discard((room,channel))

        self.sio.emit("leave", data)

class BreezeConnect():

    def __init__(self, api_key):  # needed for hashing json data
        self.user_id = None
        self.api_key = api_key
        self.session_key = None
        self.secret_key = None
        self.sio_rate_refresh_handler = None
        self.sio_order_refresh_handler = None
        self.sio_ohlcv_stream_handler = None
        self.api_handler = None
        self.on_ticks = None
        self.on_ticks2 = None #for strategy algo, not to expose to users
        self.stock_script_dict_list = []
        self.token_script_dict_list = []
        self.tux_to_user_value = config.TUX_TO_USER_MAP
        self.orderconnect = 0

    def socket_connection_response(self,message):
        return {"message":message}

    def subscribe_exception(self,message):
        return Exception(message)

    def _ws_connect(self,handler,order_flag=False,ohlcv_flag=False,strategy_flag = False): 
            if order_flag or strategy_flag:
                if not self.sio_order_refresh_handler:
                    self.sio_order_refresh_handler = SocketEventBreeze("/", self)
                if(self.orderconnect == 0):
                    self.sio_order_refresh_handler.connect(config.LIVE_FEEDS_URL)
                    self.orderconnect+=1
                else:
                    pass
            elif ohlcv_flag:
                if not self.sio_ohlcv_stream_handler:
                    self.sio_ohlcv_stream_handler = SocketEventBreeze("/", self)
                self.sio_ohlcv_stream_handler.connect(config.LIVE_OHLC_STREAM_URL,is_ohlc_stream=True)           
            else:
                if not self.sio_rate_refresh_handler: 
                    self.sio_rate_refresh_handler = SocketEventBreeze("/", self)
                self.sio_rate_refresh_handler.connect(config.LIVE_STREAM_URL)
    
    def ws_disconnect(self):   
        response = []       
        if not self.sio_rate_refresh_handler:
            response.append(self.socket_connection_response(resp_message.RATE_REFRESH_NOT_CONNECTED.value))
        else:
            self.sio_rate_refresh_handler.on_disconnect()
            self.sio_rate_refresh_handler = None
            response.append(self.socket_connection_response(resp_message.RATE_REFRESH_DISCONNECTED.value))
        
        if not self.sio_ohlcv_stream_handler:
            response.append(self.socket_connection_response(resp_message.OHLCV_STREAM_NOT_CONNECTED.value))
        else:
            self.sio_ohlcv_stream_handler.on_disconnect()
            self.sio_ohlcv_stream_handler = None
            response.append(self.socket_connection_response(resp_message.OHLCV_STREAM_DISCONNECTED.value))
        
        if not self.sio_order_refresh_handler:
            response.append(self.socket_connection_response(resp_message.ORDER_REFRESH_NOT_CONNECTED.value))
        else:
            self.orderconnect = 0
            self.sio_order_refresh_handler.on_disconnect()
            self.sio_order_refresh_handler = None
            response.append(self.socket_connection_response(resp_message.ORDER_REFRESH_DISCONNECTED.value))
        websocket_logger.debug(response)
        return(response)

    def ws_disconnect_ohlc(self):
        if self.sio_rate_refresh_handler:
            self.sio_rate_refresh_handler.on_disconnect()
            self.sio_rate_refresh_handler = None
        if not self.sio_ohlcv_stream_handler:
            return self.socket_connection_response(resp_message.OHLCV_STREAM_NOT_CONNECTED.value)
        else:
            self.sio_ohlcv_stream_handler.on_disconnect()
            self.sio_ohlcv_stream_handler = None
            return self.socket_connection_response(resp_message.OHLCV_STREAM_DISCONNECTED.value)
    
    def ws_connect(self):
        self._ws_connect(self.sio_rate_refresh_handler,False)
        
    def get_data_from_stock_token_value(self, input_stock_token):
        try:
            output_data = {}
            stock_token = input_stock_token.split(".")
            exchange_type, stock_token = stock_token[0], stock_token[1].split("!")[1]
            exchange_code_list = {
                "1": "BSE",
                "4": "NSE",
                "13": "NDX",
                "6": "MCX",
            }
            exchange_code_name = exchange_code_list.get(exchange_type, False)
            if exchange_code_name == False:
                self.subscribe_exception(except_message.WRONG_EXCHANGE_CODE_EXCEPTION.value)
            elif exchange_code_name.lower() == "bse":
                stock_data = self.token_script_dict_list[0].get(stock_token, False)
                if stock_data == False:
                    self.subscribe_exception(except_message.STOCK_NOT_EXIST_EXCEPTION.value.format("BSE",input_stock_token))
            elif exchange_code_name.lower() == "nse":
                stock_data = self.token_script_dict_list[1].get(stock_token, False)
                if stock_data == False:
                    stock_data = self.token_script_dict_list[4].get(stock_token, False)
                    if stock_data == False:    
                        self.subscribe_exception(except_message.STOCK_NOT_EXIST_EXCEPTION.value.format("i.e. NSE or NFO",input_stock_token))
                    else:
                        exchange_code_name = "NFO"
            elif exchange_code_name.lower() == "ndx":
                stock_data = self.token_script_dict_list[2].get(stock_token, False)
                if stock_data == False:
                    self.subscribe_exception(except_message.STOCK_NOT_EXIST_EXCEPTION.value.format("NDX",input_stock_token))
            elif exchange_code_name.lower() == "mcx":
                stock_data = self.token_script_dict_list[3].get(stock_token, False)
                if stock_data == False:
                    self.subscribe_exception(except_message.STOCK_NOT_EXIST_EXCEPTION.value.format("MCX",input_stock_token))
            output_data["stock_name"] = stock_data[1]
            if exchange_code_name.lower() not in ["nse", "bse"]:
                product_type = stock_data[0].split("-")[0]
                if product_type.lower() == "fut":
                    output_data["product_type"] = "Futures"
                if product_type.lower() == "opt":
                    output_data["product_type"] = "Options"
                date_string = ""
                for date in stock_data[0].split("-")[2:5]:
                    date_string += date + "-"
                output_data["expiry_date"] = date_string[:-1]
                if len(stock_data[0].split("-")) > 5:
                    output_data["strike_price"] = stock_data[0].split("-")[5]
                    right = stock_data[0].split("-")[6]
                    if right.upper() == "PE":
                        output_data["right"] = "Put"
                    if right.upper() == "CE":
                        output_data["right"] = "Call"
            return output_data
        except Exception as e:
            return {}

    def get_stock_token_value(self, exchange_code="", stock_code="", product_type="", expiry_date="", strike_price="", right="", get_exchange_quotes=True, get_market_depth=True):
        try:
            if get_exchange_quotes == False and get_market_depth == False:
                self.subscribe_exception(except_message.QUOTE_DEPTH_EXCEPTION.value)
            else:
                exchange_code_name = ""
                exchange_code_list = {
                    "BSE": "1.",
                    "NSE": "4.",
                    "NDX": "13.",
                    "MCX": "6.",
                    "NFO": "4.",
                    "BFO": "2.",
                }

                #only for rate refresh live feeds
                if self.interval == "" or self.interval == None:
                    exchange_code_list["BFO"] = "8."

                exchange_code_name = exchange_code_list.get(exchange_code, False)
                if exchange_code_name == False:
                    self.subscribe_exception(except_message.EXCHANGE_CODE_EXCEPTION.value)
                elif stock_code == "":
                    self.subscribe_exception(except_message.STOCK_CODE_EXCEPTION.value)
                else:
                    token_value = False
                    if exchange_code.lower() == "bse":
                        token_value = self.stock_script_dict_list[0].get(stock_code, False)
                    elif exchange_code.lower() == "nse":
                        token_value = self.stock_script_dict_list[1].get(stock_code, False)
                    else:
                        if expiry_date == "":
                            self.subscribe_exception(except_message.EXPIRY_DATE_EXCEPTION.value)
                        if product_type.lower() == "futures":
                            contract_detail_value = "FUT"
                        elif product_type.lower() == "options":
                            contract_detail_value = "OPT"
                        else:
                            self.subscribe_exception(except_message.PRODUCT_TYPE_EXCEPTION.value)
                        contract_detail_value = contract_detail_value + "-" + stock_code + "-" + expiry_date
                        if product_type.lower() == "options":
                            if strike_price == "":
                                self.subscribe_exception(except_message.STRIKE_PRICE_EXCEPTION.value)
                            else:
                                contract_detail_value = contract_detail_value + "-" + strike_price
                            if right.lower() == "put":
                                contract_detail_value = contract_detail_value + "-" + "PE"
                            elif right.lower() == "call":
                                contract_detail_value = contract_detail_value + "-" + "CE"
                            else:
                                self.subscribe_exception(except_message.RIGHT_EXCEPTION.value)
                        if exchange_code.lower() == "ndx":
                            token_value = self.stock_script_dict_list[2].get(contract_detail_value, False)
                        elif exchange_code.lower() == "mcx":
                            token_value = self.stock_script_dict_list[3].get(contract_detail_value, False)
                        elif exchange_code.lower() == "nfo":
                            token_value = self.stock_script_dict_list[4].get(contract_detail_value, False)
                        elif exchange_code.lower() == "bfo":
                            token_value = self.stock_script_dict_list[5].get(contract_detail_value, False)
                    if token_value == False:
                        self.subscribe_exception(except_message.STOCK_INVALID_EXCEPTION.value)
                    exchange_quotes_token_value = False
                    if get_exchange_quotes != False:
                        exchange_quotes_token_value = str(exchange_code_name) + "1!" + str(token_value)
                    market_depth_token_value = False
                    if get_market_depth != False:
                        market_depth_token_value = str(exchange_code_name) + "2!" + str(token_value)
                    return exchange_quotes_token_value, market_depth_token_value
        except Exception as e:
            return e

    def subscribe_feeds(self, stock_token="", exchange_code="", stock_code="", product_type="", expiry_date="", strike_price="", right="", interval = "", get_exchange_quotes=True, get_market_depth=True, get_order_notification=False):
        try:
            self.interval = interval
            if(self.sio_rate_refresh_handler and self.sio_rate_refresh_handler.authentication == False):
                websocket_logger.debug(except_message.AUTHENICATION_EXCEPTION.value)
                raise Exception(except_message.AUTHENICATION_EXCEPTION.value)

            if interval != "":
                if interval not in config.INTERVAL_TYPES_STREAM_OHLC:
                    websocket_logger.error(except_message.STREAM_OHLC_INTERVAL_ERROR.value)
                    raise Exception(except_message.STREAM_OHLC_INTERVAL_ERROR.value)
                else:
                    interval = config.channel_interval_map[interval]
            if self.sio_rate_refresh_handler:
                return_object = {}
                if self.sio_order_refresh_handler and stock_token in config.STRATEGY_SUBSCRIPTION:
                    self._ws_connect(self.sio_order_refresh_handler,strategy_flag=True)
                    self.sio_order_refresh_handler.watch(stock_token)
                    return_object = self.socket_connection_response(resp_message.STRATEGY_STREAM_SUBSCRIBED.value.format(stock_token))
                    websocket_logger.debug(return_object)
                    return return_object
                if get_order_notification == True:
                    self._ws_connect(self.sio_order_refresh_handler,order_flag=True)
                    self.sio_order_refresh_handler.notify()
                    return_object = self.socket_connection_response(resp_message.ORDER_NOTIFICATION_SUBSRIBED.value)
                    websocket_logger.debug(return_object)
                    return return_object
                if stock_token != "":
                    if interval!="":
                        if self.sio_ohlcv_stream_handler is None:
                            self._ws_connect(self.sio_ohlcv_stream_handler,ohlcv_flag=True)
                        self.sio_ohlcv_stream_handler.watch_stream_data(stock_token,interval)
                    else:
                        self.sio_rate_refresh_handler.watch(stock_token)
                    return_object = self.socket_connection_response(resp_message.STOCK_SUBSCRIBE_MESSAGE.value.format(stock_token))
                elif get_order_notification == True and exchange_code == "":
                    websocket_logger.debug(return_object)
                    return return_object
                else:
                    exchange_quotes_token, market_depth_token = self.get_stock_token_value(exchange_code=exchange_code, stock_code=stock_code, product_type=product_type, expiry_date=expiry_date, strike_price=strike_price, right=right, get_exchange_quotes=get_exchange_quotes, get_market_depth=get_market_depth)
                    if interval!="":
                        if self.sio_ohlcv_stream_handler is None:
                            self._ws_connect(self.sio_ohlcv_stream_handler,ohlcv_flag=True)
                        self.sio_ohlcv_stream_handler.watch_stream_data(exchange_quotes_token,interval)
                    else:
                        if exchange_quotes_token != False:
                            self.sio_rate_refresh_handler.watch(exchange_quotes_token)
                        if market_depth_token != False:
                            self.sio_rate_refresh_handler.watch(market_depth_token)
                    return_object =  self.socket_connection_response(resp_message.STOCK_SUBSCRIBE_MESSAGE.value.format(stock_code))
                websocket_logger.debug(return_object)
                return return_object
        except Exception as e:
            websocket_logger.error(f"Exception while subscribing to feeds {e}")
            return f"Exception while subscribing to feeds {e}"

    def unsubscribe_feeds(self, stock_token="", exchange_code="", stock_code="", product_type="", expiry_date="", strike_price="", right="",interval = "",get_exchange_quotes=True, get_market_depth=True,get_order_notification=False):
        try:
            if interval != "":
                if interval not in config.INTERVAL_TYPES_STREAM_OHLC:
                    websocket_logger.error(except_message.STREAM_OHLC_INTERVAL_ERROR.value)
                    raise Exception(except_message.STREAM_OHLC_INTERVAL_ERROR.value)
                else:
                    interval = config.channel_interval_map[interval]

            if(get_order_notification == True):
                if self.sio_order_refresh_handler:
                    self.sio_order_refresh_handler.on_disconnect()
                    self.sio_order_refresh_handler = None
                    self.orderconnect = 0
                    return self.socket_connection_response(resp_message.ORDER_REFRESH_DISCONNECTED.value)
                else:
                    return self.socket_connection_response(resp_message.ORDER_REFRESH_NOT_CONNECTED.value)

            if(stock_token in config.STRATEGY_SUBSCRIPTION):
                if self.sio_order_refresh_handler:
                    self.sio_order_refresh_handler.unwatch(stock_token)
                    return self.socket_connection_response(resp_message.STRATEGY_STREAM_UNSUBSCRIBED.value.format(stock_token))
                else:
                    return self.socket_connection_response(resp_message.STRATEGY_STREAM_NOT_CONNECTED.value)

            if self.sio_rate_refresh_handler:
                if stock_token != "":
                    if interval != "":
                        if self.sio_ohlcv_stream_handler is not None:
                            self.sio_ohlcv_stream_handler.unwatch(stock_token)
                    else:
                        self.sio_rate_refresh_handler.unwatch(stock_token)
                    return self.socket_connection_response(resp_message.STOCK_UNSUBSCRIBE_MESSAGE.value.format(stock_token))
                else:
                    exchange_quotes_token, market_depth_token = self.get_stock_token_value(exchange_code=exchange_code, stock_code=stock_code, product_type=product_type, expiry_date=expiry_date, strike_price=strike_price, right=right, get_exchange_quotes=get_exchange_quotes, get_market_depth=get_market_depth)
                    if interval != "":
                        if self.sio_ohlcv_stream_handler is not None:
                            self.sio_ohlcv_stream_handler.unwatch(exchange_quotes_token)
                    else:
                        if exchange_quotes_token != False:
                            self.sio_rate_refresh_handler.unwatch(exchange_quotes_token)
                        if market_depth_token != False:
                            self.sio_rate_refresh_handler.unwatch(market_depth_token)
                    return self.socket_connection_response(resp_message.STOCK_UNSUBSCRIBE_MESSAGE.value.format(stock_code))
        except Exception as e:
            websocket_logger.error(f"Error while unsubscribing to feeds : {e}")
            return f"Exception while unsubscribing to feeds {e}"

    def parse_ohlc_data(self,data):
        split_data = data.split(",")
        if split_data[0] in ["NSE","BSE"]:
            parsed_data = {
                "interval":config.feed_interval_map[split_data[8]],
                "exchange_code":split_data[0],
                "stock_code":split_data[1],
                "low":split_data[2],
                "high":split_data[3],
                "open":split_data[4],
                "close":split_data[5],
                "volume":split_data[6],
                "datetime":split_data[7]
            }
        elif split_data[0] in ["BFO","NFO","NDX","MCX"]:
            if len(split_data) == 13:
                parsed_data = {
                    "interval":config.feed_interval_map[split_data[12]],
                    "exchange_code":split_data[0],
                    "stock_code":split_data[1],
                    "expiry_date":split_data[2],
                    "strike_price":split_data[3],
                    "right_type":split_data[4],
                    "low":split_data[5],
                    "high":split_data[6],
                    "open":split_data[7],
                    "close":split_data[8],
                    "volume":split_data[9],
                    "oi":split_data[10],
                    "datetime":split_data[11]
                }
            else:
                parsed_data = {
                    "interval":config.feed_interval_map[split_data[10]],
                    "exchange_code":split_data[0],
                    "stock_code":split_data[1],
                    "expiry_date":split_data[2],
                    "low":split_data[3],
                    "high":split_data[4],
                    "open":split_data[5],
                    "close":split_data[6],
                    "volume":split_data[7],
                    "oi":split_data[8],
                    "datetime":split_data[9]
                }
        return parsed_data

    def parse_market_depth(self, data, exchange):
        depth = []
        counter = 0
        for lis in data:
            counter += 1
            dict = {}
            if exchange == '1':
                dict["BestBuyRate-"+str(counter)] = lis[0]
                dict["BestBuyQty-"+str(counter)] = lis[1]
                dict["BestSellRate-"+str(counter)] = lis[2]
                dict["BestSellQty-"+str(counter)] = lis[3]
                depth.append(dict)
            elif exchange == '8':
                dict["BestBuyRate-"+str(counter)] = lis[0]
                dict["BestBuyQty-"+str(counter)] = lis[1]
                dict["BuyNoOfOrders-"+str(counter)] = lis[2]
                dict["BestSellRate-"+str(counter)] = lis[3]
                dict["BestSellQty-"+str(counter)] = lis[4]
                dict["SellNoOfOrders-"+str(counter)] = lis[5]
                depth.append(dict)
            else:
                dict["BestBuyRate-"+str(counter)] = lis[0]
                dict["BestBuyQty-"+str(counter)] = lis[1]
                dict["BuyNoOfOrders-"+str(counter)] = lis[2]
                dict["BuyFlag-"+str(counter)] = lis[3]
                dict["BestSellRate-"+str(counter)] = lis[4]
                dict["BestSellQty-"+str(counter)] = lis[5]
                dict["SellNoOfOrders-"+str(counter)] = lis[6]
                dict["SellFlag-"+str(counter)] = lis[7]
                depth.append(dict)
        return depth

    def parse_data(self, data):
        if data and type(data) == list and len(data) > 0 and type(data[0]) == str and "!" not in data[0] and len(data) == 19:
            #if data and type(data) == list and len(data) > 0 and type(data[0]) == str and "!" not in data[0] and len(data) == 19:
            iclick_data = dict()
            #iclick_data['sequence_number'] = data[0]
            iclick_data['stock_name'] = data[0]
            iclick_data['stock_code'] = data[1]
            iclick_data['action_type'] = data[2]
            iclick_data['expiry_date'] = data[3]
            iclick_data['strike_price'] = data[4]
            iclick_data['option_type'] = data[5]
            iclick_data['stock_description'] = data[6]
            iclick_data['recommended_price_and_date'] = data[7]
            iclick_data['recommended_price_from'] = data[8]
            iclick_data['recommended_price_to'] = data[9]
            iclick_data['recommended_date'] = data[10]
            iclick_data['target_price'] = data[11]
            iclick_data['sltp_price'] = data[12]
            iclick_data['part_profit_percentage'] = data[13]
            iclick_data['profit_price'] = data[14]
            iclick_data['exit_price'] = data[15]
            iclick_data['recommended_update'] = data[16]
            iclick_data['iclick_status'] = data[17]
            iclick_data['subscription_type'] = data[18]
            return(iclick_data)
        if data and type(data) == list and len(data) > 0 and type(data[0]) == str and "!" not in data[0] and len(data) == 28:
            strategy_dict = dict()
            strategy_dict['strategy_date'] = data[0]
            strategy_dict['modification_date'] = data[1]
            strategy_dict['portfolio_id'] = data[2]
            strategy_dict['call_action'] = data[3]
            strategy_dict['portfolio_name'] = data[4]
            strategy_dict['exchange_code'] = data[5]
            strategy_dict['product_type'] = data[6]
            #strategy_dict['INDEX/STOCK'] = data[7]
            strategy_dict['underlying'] = data[8]
            strategy_dict['expiry_date'] = data[9]
            #strategy_dict['OCR_EXER_TYP'] = data[10]
            strategy_dict['option_type'] = data[11]
            strategy_dict['strike_price'] = data[12]
            strategy_dict['action'] = data[13]
            strategy_dict['recommended_price_from'] = data[14]
            strategy_dict['recommended_price_to'] = data[15]
            strategy_dict['minimum_lot_quantity'] = data[16]
            strategy_dict['last_traded_price'] = data[17]
            strategy_dict['best_bid_price'] = data[18]
            strategy_dict['best_offer_price'] = data[19]
            strategy_dict['last_traded_quantity'] = data[20]
            strategy_dict['target_price'] = data[21]           
            strategy_dict['expected_profit_per_lot'] = data[22]
            strategy_dict['stop_loss_price'] = data[23]
            strategy_dict['expected_loss_per_lot'] = data[24]
            strategy_dict['total_margin'] = data[25]
            strategy_dict['leg_no'] = data[26]
            strategy_dict['status'] = data[27]
            return(strategy_dict)
        if data and type(data) == list and len(data) > 0 and type(data[0]) == str and "!" not in data[0]:
            order_dict = {}
            order_dict["sourceNumber"] = data[0]                            #Source Number
            order_dict["group"] = data[1]                                   #Group
            order_dict["userId"] = data[2]                                  #User_id
            order_dict["key"] = data[3]                                     #Key
            order_dict["messageLength"] = data[4]                           #Message Length
            order_dict["requestType"] = data[5]                             #Request Type
            order_dict["messageSequence"] = data[6]                         #Message Sequence
            order_dict["messageDate"] = data[7]                             #Date
            order_dict["messageTime"] = data[8]                             #Time
            order_dict["messageCategory"] = data[9]                         #Message Category
            order_dict["messagePriority"] = data[10]                        #Priority
            order_dict["messageType"] = data[11]                            #Message Type
            order_dict["orderMatchAccount"] = data[12]                      #Order Match Account
            order_dict["orderExchangeCode"] = data[13]                      #Exchange Code
            if data[11] == '4' or data[11] == '5':
                order_dict["stockCode"] = data[14]                     #Stock Code
                order_dict["orderFlow"] = self.tux_to_user_value['orderFlow'].get(str(data[15]).upper(),str(data[15]))                          # Order Flow
                order_dict["limitMarketFlag"] = self.tux_to_user_value['limitMarketFlag'].get(str(data[16]).upper(),str(data[16]))                    #Limit Market Flag
                order_dict["orderType"] = self.tux_to_user_value['orderType'].get(str(data[17]).upper(),str(data[17]))                          #OrderType
                order_dict["orderLimitRate"] = data[18]                     #Limit Rate
                order_dict["productType"] = self.tux_to_user_value['productType'].get(str(data[19]).upper(),str(data[19]))                        #Product Type
                order_dict["orderStatus"] = self.tux_to_user_value['orderStatus'].get(str(data[20]).upper(),str(data[20]))                        # Order Status
                order_dict["orderDate"] = data[21]                          #Order  Date
                order_dict["orderTradeDate"] = data[22]                     #Trade Date
                order_dict["orderReference"] = data[23]                     #Order Reference
                order_dict["orderQuantity"] = data[24]                      #Order Quantity
                order_dict["openQuantity"] = data[25]                       #Open Quantity
                order_dict["orderExecutedQuantity"] = data[26]              #Order Executed Quantity
                order_dict["cancelledQuantity"] = data[27]                  #Cancelled Quantity
                order_dict["expiredQuantity"] = data[28]                    #Expired Quantity
                order_dict["orderDisclosedQuantity"] = data[29]             # Order Disclosed Quantity
                order_dict["orderStopLossTrigger"] = data[30]               #Order Stop Loss Triger
                order_dict["orderSquareFlag"] = data[31]                    #Order Square Flag
                order_dict["orderAmountBlocked"] = data[32]                 # Order Amount Blocked
                order_dict["orderPipeId"] = data[33]                        #Order PipeId
                order_dict["channel"] = data[34]                            #Channel
                order_dict["exchangeSegmentCode"] = data[35]                #Exchange Segment Code
                order_dict["exchangeSegmentSettlement"] = data[36]          #Exchange Segment Settlement 
                order_dict["segmentDescription"] = data[37]                 #Segment Description
                order_dict["marginSquareOffMode"] = data[38]                #Margin Square Off Mode
                order_dict["orderValidDate"] = data[40]                     #Order Valid Date
                order_dict["orderMessageCharacter"] = data[41]              #Order Message Character
                order_dict["averageExecutedRate"] = data[42]                #Average Exited Rate
                order_dict["orderPriceImprovementFlag"] = data[43]          #Order Price Flag
                order_dict["orderMBCFlag"] = data[44]                       #Order MBC Flag
                order_dict["orderLimitOffset"] = data[45]                   #Order Limit Offset
                order_dict["systemPartnerCode"] = data[46]                  #System Partner Code
            elif data[11] == '6' or data[11] == '7':
                order_dict["stockCode"] = data[14]                         #stockCode
                order_dict["productType"] =  self.tux_to_user_value['productType'].get(str(data[15]).upper(),str(data[15]))                        #Product Type
                order_dict["optionType"] = self.tux_to_user_value['optionType'].get(str(data[16]).upper(),str(data[16]))                         #Option Type
                order_dict["exerciseType"] = data[17]                       #Exercise Type
                order_dict["strikePrice"] = data[18]                        #Strike Price
                order_dict["expiryDate"] = data[19]                         #Expiry Date
                order_dict["orderValidDate"] = data[20]                     #Order Valid Date
                order_dict["orderFlow"] = self.tux_to_user_value['orderFlow'].get(str(data[21]).upper(),str(data[21]))                          #Order  Flow
                order_dict["limitMarketFlag"] = self.tux_to_user_value['limitMarketFlag'].get(str(data[22]).upper(),str(data[22]))                    #Limit Market Flag
                order_dict["orderType"] = self.tux_to_user_value['orderType'].get(str(data[23]).upper(),str(data[23]))                          #Order Type
                order_dict["limitRate"] = data[24]                          #Limit Rate
                order_dict["orderStatus"] = self.tux_to_user_value['orderStatus'].get(str(data[25]).upper(),str(data[25]))                        #Order Status
                order_dict["orderReference"] = data[26]                     #Order Reference
                order_dict["orderTotalQuantity"] = data[27]                 #Order Total Quantity
                order_dict["executedQuantity"] = data[28]                   #Executed Quantity
                order_dict["cancelledQuantity"] = data[29]                  #Cancelled Quantity
                order_dict["expiredQuantity"] = data[30]                    #Expired Quantity
                order_dict["stopLossTrigger"] = data[31]                    #Stop Loss Trigger
                order_dict["specialFlag"] = data[32]                        #Special Flag
                order_dict["pipeId"] = data[33]                             #PipeId
                order_dict["channel"] = data[34]                            #Channel
                order_dict["modificationOrCancelFlag"] = data[35]           #Modification or Cancel Flag
                order_dict["tradeDate"] = data[36]                          #Trade Date
                order_dict["acknowledgeNumber"] = data[37]                  #Acknowledgement Number
                order_dict["stopLossOrderReference"] = data[38]             #Stop Loss Order Reference
                order_dict["totalAmountBlocked"] = data[39]                 # Total Amount Blocked
                order_dict["averageExecutedRate"] = data[40]                #Average Executed Rate
                order_dict["cancelFlag"] = data[41]                         #Cancel Flag
                order_dict["squareOffMarket"] = data[42]                    #SquareOff Market
                order_dict["quickExitFlag"] = data[43]                      #Quick Exit Flag
                order_dict["stopValidTillDateFlag"] = data[44]              #Stop Valid till Date Flag
                order_dict["priceImprovementFlag"] = data[45]               #Price Improvement Flag
                order_dict["conversionImprovementFlag"] = data[46]          #Conversion Improvement Flag
                order_dict["trailUpdateCondition"] = data[47]               #Trail Update Condition
                order_dict["systemPartnerCode"] = data[48]                  #System Partner Code
            return order_dict
        exchange = str.split(data[0], '!')[0].split('.')[0]
        data_type = str.split(data[0], '!')[0].split('.')[1]
        if exchange == '6':
            data_dict = {}
            data_dict["symbol"] = data[0]
            data_dict["AndiOPVolume"] = data[1]
            data_dict["Reserved"] = data[2]
            data_dict["IndexFlag"] = data[3]
            data_dict["ttq"] = data[4]
            data_dict["last"] = data[5]
            data_dict["ltq"] = data[6]
            data_dict["ltt"] = datetime.fromtimestamp(data[7]).strftime('%c')
            data_dict["AvgTradedPrice"] = data[8]
            data_dict["TotalBuyQnt"] = data[9]
            data_dict["TotalSellQnt"] = data[10]
            data_dict["ReservedStr"] = data[11]
            data_dict["ClosePrice"] = data[12]
            data_dict["OpenPrice"] = data[13]
            data_dict["HighPrice"] = data[14]
            data_dict["LowPrice"] = data[15]
            data_dict["ReservedShort"] = data[16]
            data_dict["CurrOpenInterest"] = data[17]
            data_dict["TotalTrades"] = data[18]
            data_dict["HightestPriceEver"] = data[19]
            data_dict["LowestPriceEver"] = data[20]
            data_dict["TotalTradedValue"] = data[21]
            marketDepthIndex = 0
            for i in range(22, len(data)):
                data_dict["Quantity-"+str(marketDepthIndex)] = data[i][0]
                data_dict["OrderPrice-"+str(marketDepthIndex)] = data[i][1]
                data_dict["TotalOrders-"+str(marketDepthIndex)] = data[i][2]
                data_dict["Reserved-"+str(marketDepthIndex)] = data[i][3]
                data_dict["SellQuantity-"+str(marketDepthIndex)] = data[i][4]
                data_dict["SellOrderPrice-"+str(marketDepthIndex)] = data[i][5]
                data_dict["SellTotalOrders-"+str(marketDepthIndex)] = data[i][6]
                data_dict["SellReserved-"+str(marketDepthIndex)] = data[i][7]
                marketDepthIndex += 1
        if exchange == '3':
            nifty_data = dict()
            nifty_data['stock_code'] = data[0]
            nifty_data['open'] = data[1]
            nifty_data['high'] = data[2]
            nifty_data['low'] = data[3]
            nifty_data['previous_close'] = data[4]
            nifty_data['last_trade_price'] = data[5]
            nifty_data['last_trade_quantity'] = data[6]
            nifty_data['last_traded_time'] = data[7]
            nifty_data['total_traded_volume'] = data[8]
            nifty_data['percentage_change'] = data[9]
            nifty_data['absolute_change'] = data[10]
            nifty_data['weighted_average'] = data[11]
            nifty_data['bid_price'] = data[12]
            nifty_data['bid_quantity'] = data[13]
            nifty_data['offer_price'] = data[14]
            nifty_data['offer_quantity'] = data[15]
            nifty_data['open_interest_value'] = data[16]
            # nifty_data['expiry_date'] = data[17]
            return(nifty_data)  
        elif data_type == '1':
            data_dict = {
                "symbol": data[0],
                "open": data[1],
                "last": data[2],
                "high": data[3],
                "low": data[4],
                "change": data[5],
                "bPrice": data[6],
                "bQty": data[7],
                "sPrice": data[8],
                "sQty": data[9],
                "ltq": data[10],
                "avgPrice": data[11],
                "quotes": "Quotes Data"
            }
            # For NSE & BSE conversion
            if len(data) == 21:
                data_dict["ttq"] = data[12]
                data_dict["totalBuyQt"] = data[13]
                data_dict["totalSellQ"] = data[14]
                data_dict["ttv"] = data[15]
                data_dict["trend"] = data[16]
                data_dict["lowerCktLm"] = data[17]
                data_dict["upperCktLm"] = data[18]
                data_dict["ltt"] = datetime.fromtimestamp(
                    data[19]).strftime('%c')
                data_dict["close"] = data[20]
            # For FONSE & CDNSE conversion
            elif len(data) == 23:
                data_dict["OI"] = data[12]
                data_dict["CHNGOI"] = data[13]
                data_dict["ttq"] = data[14]
                data_dict["totalBuyQt"] = data[15]
                data_dict["totalSellQ"] = data[16]
                data_dict["ttv"] = data[17]
                data_dict["trend"] = data[18]
                data_dict["lowerCktLm"] = data[19]
                data_dict["upperCktLm"] = data[20]
                data_dict["ltt"] = datetime.fromtimestamp(
                    data[21]).strftime('%c')
                data_dict["close"] = data[22]
        else:
            data_dict = {
                "symbol": data[0],
                "time": datetime.fromtimestamp(data[1]).strftime('%c'),
                "depth": self.parse_market_depth(data[2], exchange),
                "quotes": "Market Depth"
            }
        if exchange == '4' and len(data) == 21:
            data_dict['exchange'] = 'NSE Equity'
        elif exchange == '1':
            data_dict['exchange'] = 'BSE'
        elif exchange == '13':
            data_dict['exchange'] = 'NSE Currency'
        elif exchange == '4' and len(data) == 23:
            data_dict['exchange'] = 'NSE Futures & Options'
        elif exchange == '6':
            data_dict['exchange'] = 'Commodity'
        return data_dict

    def api_util(self):
        try:
            headers = {
                "Content-Type": "application/json"
            }
            body = {
                "SessionToken": self.session_key,
                "AppKey": self.api_key
            }
            body = json.dumps(body, separators=(',', ':'))
            url = config.API_URL + api_endpoint.CUST_DETAILS.value
            response = requests.get(url=url, data=body, headers=headers)
            json_data = response.json()
            if 'Success' in json_data and json_data['Success'] is not None:
                base64_session_token = json_data['Success']['session_token']
                result = base64.b64decode(base64_session_token.encode('ascii')).decode('ascii')
                self.user_id = result.split(":")[0]
                self.session_key = result.split(":")[1]
            elif 'Status' in json_data and 'Error' in json_data and json_data['Status'] != 200:
                if json_data['Error'] == 'Invalid session.':
                    raise Exception(except_message.SESSIONKEY_INCORRECT.value)
                elif json_data['Error'] == 'Public Key does not exist.':
                    raise Exception(except_message.APPKEY_INCORRECT.value)
                elif json_data['Error'] == 'Resource not available.':
                    raise Exception(except_message.SESSIONKEY_EXPIRED.value)
                else:
                    raise Exception(except_message.CUSTOMERDETAILS_API_EXCEPTION.value)
            else:
                raise Exception("Unexpected format in API response")
        except json.decoder.JSONDecodeError:
            # Handle JSON decoding error
            raise Exception("Invalid JSON format in API response")
        except KeyError as e:
            # Handle missing key error
            raise Exception(f"KeyError: {e} not found in API response")
        except Exception as e:
            # Handle other exceptions
            raise Exception(f"Unexpected error: {str(e)}")

  
    def convert_to_formatted_rupees(self,value: str) -> str:
        try:
            rupees = value / 100
            return format(rupees, 'f').rstrip('0').rstrip('.') 
        except Exception:
            return value


    def get_contract_name(self, underlying: str, product_type: str, expiry_date: str,
                      strike_price: str, option_type: str) -> str:
        """Build contract name like in C# getContractName()"""
        product_type = product_type.strip('"').upper()
        underlying = underlying.strip('"')
        expiry_date = expiry_date.strip('"')
        strike_price = strike_price.strip('"')
        option_type = option_type.strip('"').upper()

        if "FUT" in product_type:
            product_type = "FUT"
            contract_name = f"{product_type}-{underlying}-{expiry_date}"
        else:
            product_type = "OPT"
            strike_price = self.convert_to_formatted_rupees(strike_price)
            option_type = "CE" if "C" in option_type else "PE"
            contract_name = f"{product_type}-{underlying}-{expiry_date}-{strike_price}-{option_type}"
        return contract_name

    def get_stock_script_list(self):
        """Equivalent to C# getStockScriptList()"""
        self.stock_script_dict_list = [{},{},{},{},{},{}]   
        self.token_script_dict_list = [{},{},{},{},{},{}]

        try:
            resp = urlopen(config.SECURITY_MASTER_URL)
            zip = ZipFile(BytesIO(resp.read()))
            response = requests.get(config.SECURITY_MASTER_URL, timeout=60)
            response.raise_for_status()
            with zip as archive:
                for file_name in archive.namelist():
                    if not file_name.lower().endswith(".txt"):
                        continue

                    f_upper = file_name.upper()
                    if "FONSE" in f_upper:
                        exchange_code, idx = "NFO", 4
                    elif "FOBSE" in f_upper:
                        exchange_code, idx = "BFO", 5
                    elif "MCX" in f_upper:
                        exchange_code, idx = "MCX", 3
                    elif "NDX" in f_upper:
                        exchange_code, idx = "NDX", 2
                    elif "NSE" in f_upper:
                        exchange_code, idx = "NSE", 1
                    elif "BSE" in f_upper:
                        exchange_code, idx = "BSE", 0
                    else:
                        continue

                    with zip.open(file_name) as file:
                        reader = csv.reader(io.TextIOWrapper(file, encoding='utf-8'))
                        # header = next(reader, None)  # skip header
                        for columns in reader:
                            if len(columns) < 5:
                                continue

                            if exchange_code in ("BSE", "NSE"):
                                token = columns[0].strip('"')
                                stock_code = columns[1].strip('"')
                                company_name = columns[3].strip('"')
                                self.stock_script_dict_list[idx][stock_code] = token
                                self.token_script_dict_list[idx][token] = [stock_code, company_name]

                            elif exchange_code in ("NFO", "BFO"):
                                contract_name = self.get_contract_name(
                                    columns[2], columns[3], columns[4], columns[5], columns[6])
                                token = columns[0].strip('"')
                                company_name = columns[29].strip('"') if len(columns) > 29 else ""
                                self.stock_script_dict_list[idx][contract_name] = token
                                self.token_script_dict_list[idx][token] = [contract_name, company_name]

                            elif exchange_code == "MCX":
                                contract_name = self.get_contract_name(
                                    columns[2], columns[3], columns[7], columns[9], columns[8]
                                )
                                token = columns[0].strip('"')
                                company_name = columns[4].strip('"')
                                self.stock_script_dict_list[idx][contract_name] = token
                                self.token_script_dict_list[idx][token] = [contract_name, company_name]

                            elif exchange_code == "NDX":
                                contract_name = self.get_contract_name(
                                    columns[2], columns[3], columns[4], columns[5], columns[6]
                                )
                                token = columns[0].strip('"')
                                stock_code = columns[2].strip('"')
                                company_name = columns[29].strip('"') if len(columns) > 29 else ""
                                self.stock_script_dict_list[idx][stock_code] = token
                                self.token_script_dict_list[idx][token] = [stock_code, company_name]
            return self.token_script_dict_list

        except Exception as ex:
            print(f"Error loading SecurityMaster.zip: {ex}")
            return self.token_script_dict_list

    def generate_session(self, api_secret, session_token):
        self.session_key = session_token
        self.secret_key = api_secret
        self.api_util()
        self.get_stock_script_list()
        self.api_handler = ApificationBreeze(self)

    def get_customer_details(self, api_session=""):
            if self.api_handler:
                return self.api_handler.get_customer_details(api_session)

    def get_demat_holdings(self):
            if self.api_handler:
                return self.api_handler.get_demat_holdings()

    def get_funds(self):
            if self.api_handler:
                return self.api_handler.get_funds()

    def set_funds(self, transaction_type="", amount="", segment=""):
            if self.api_handler:
                return self.api_handler.set_funds(transaction_type, amount, segment)

    def get_historical_data(self, interval="", from_date="", to_date="", stock_code="", exchange_code="", product_type="", expiry_date="", right="", strike_price=""):   
            if self.api_handler:
                return self.api_handler.get_historical_data(interval, from_date, to_date, stock_code, exchange_code, product_type, expiry_date, right, strike_price)

    def get_historical_data_v2(self, interval="", from_date="", to_date="", stock_code="", exchange_code="", product_type="", expiry_date="", right="", strike_price=""):
            if self.api_handler:
                return self.api_handler.get_historical_data_v2(interval, from_date, to_date, stock_code, exchange_code, product_type, expiry_date, right, strike_price)
        
    def add_margin(self, product_type="", stock_code="", exchange_code="", settlement_id="", add_amount="", margin_amount="", open_quantity="", cover_quantity="", category_index_per_stock="", expiry_date="", right="", contract_tag="", strike_price="", segment_code=""):
            if self.api_handler:
                return self.api_handler.add_margin(product_type, stock_code, exchange_code, settlement_id, add_amount, margin_amount, open_quantity, cover_quantity, category_index_per_stock, expiry_date, right, contract_tag, strike_price, segment_code)
        
    def get_margin(self, exchange_code=""):
            if self.api_handler:
                return self.api_handler.get_margin(exchange_code)
        
    def place_order(self, stock_code="", exchange_code="", product="", action="", order_type="", stoploss="", quantity="", price="", validity="", validity_date="", disclosed_quantity="", expiry_date="", right="", strike_price="", user_remark="",order_type_fresh="",order_rate_fresh="",settlement_id = "",order_segment_code = "",lots=""):
            if self.api_handler:
                return self.api_handler.place_order(stock_code=stock_code, exchange_code=exchange_code, product=product, action=action, order_type=order_type, stoploss=stoploss, quantity=quantity, price=price, validity=validity, validity_date=validity_date, disclosed_quantity=disclosed_quantity, expiry_date=expiry_date, right=right, strike_price=strike_price, user_remark=user_remark, order_type_fresh=order_type_fresh, order_rate_fresh=order_rate_fresh,settlement_id = settlement_id,order_segment_code = order_segment_code, lots=lots,)
        
    def get_order_detail(self, exchange_code="", order_id=""):
            if self.api_handler:
                return self.api_handler.get_order_detail(exchange_code, order_id)
        
    def get_order_list(self, exchange_code="", from_date="", to_date=""):
            if self.api_handler:
                return self.api_handler.get_order_list(exchange_code, from_date, to_date)
        
    def cancel_order(self, exchange_code="", order_id=""):
            if self.api_handler:
                return self.api_handler.cancel_order(exchange_code, order_id)
        
    def modify_order(self, order_id="", exchange_code="", order_type="", stoploss="", quantity="", price="", validity="", disclosed_quantity="", validity_date=""):
            if self.api_handler:
                return self.api_handler.modify_order(order_id, exchange_code, order_type, stoploss, quantity, price, validity, disclosed_quantity, validity_date)

    def gtt_three_leg_place_order(self, exchange_code="", stock_code="", product="", quantity="", expiry_date="", right="", strike_price="",gtt_type="", fresh_order_action="", fresh_order_price="", fresh_order_type="",index_or_stock="", trade_date="", order_details=[]):
            if self.api_handler:
                return self.api_handler.gtt_three_leg_place_order(stock_code=stock_code, exchange_code=exchange_code, product=product, quantity=quantity, expiry_date=expiry_date, right=right, strike_price=strike_price, gtt_type=gtt_type, fresh_order_action=fresh_order_action, fresh_order_price=fresh_order_price, fresh_order_type=fresh_order_type, index_or_stock=index_or_stock, trade_date=trade_date, order_details= order_details)
    
    def gtt_order_book(self, exchange_code="", from_date="", to_date=""):
            if self.api_handler:
                return self.api_handler.gtt_order_book(exchange_code, from_date, to_date)

    def gtt_three_leg_cancel_order(self, exchange_code="", gtt_order_id=""):
            if self.api_handler:
                return self.api_handler.gtt_three_leg_cancel_order(exchange_code, gtt_order_id)

    def gtt_three_leg_modify_order(self, exchange_code="", gtt_order_id="", gtt_type="", order_details=[]):
            if self.api_handler:
                return self.api_handler.gtt_three_leg_modify_order(exchange_code=exchange_code,gtt_order_id=gtt_order_id, gtt_type=gtt_type, order_details=order_details)

    def gtt_single_leg_place_order(self, exchange_code="", stock_code="", product="", quantity="", expiry_date="", right="", strike_price="", gtt_type="", index_or_stock="",trade_date="", order_details=[]):
            if self.api_handler:
                return self.api_handler.gtt_single_leg_place_order(exchange_code=exchange_code, stock_code=stock_code, product=product, quantity=quantity, expiry_date=expiry_date, right=right, strike_price=strike_price, gtt_type=gtt_type, index_or_stock=index_or_stock,trade_date=trade_date,order_details=order_details)

    def gtt_single_leg_modify_order(self, exchange_code="", gtt_order_id="", gtt_type="", order_details=[]):
            if self.api_handler:
                return self.api_handler.gtt_single_leg_modify_order(exchange_code=exchange_code, gtt_order_id=gtt_order_id, gtt_type=gtt_type, order_details=order_details)

    def gtt_single_leg_cancel_order(self,exchange_code, gtt_order_id):
            if self.api_handler:
                return self.api_handler.gtt_single_leg_cancel_order(exchange_code=exchange_code, gtt_order_id=gtt_order_id)
        
    def get_portfolio_holdings(self, exchange_code="", from_date="", to_date="", stock_code="", portfolio_type=""):
            if self.api_handler:
                return self.api_handler.get_portfolio_holdings(exchange_code, from_date, to_date, stock_code, portfolio_type)
        
    def get_portfolio_positions(self):
            if self.api_handler:
                return self.api_handler.get_portfolio_positions()
        
    def get_quotes(self, stock_code="", exchange_code="", expiry_date="", product_type="", right="", strike_price=""):
            if self.api_handler:
                return self.api_handler.get_quotes(stock_code, exchange_code, expiry_date, product_type, right, strike_price)
        
    def get_option_chain_quotes(self, stock_code="", exchange_code="", expiry_date="", product_type="", right="", strike_price=""):
            if(self.api_handler):
                return self.api_handler.get_option_chain_quotes(stock_code, exchange_code, expiry_date, product_type, right, strike_price)
        
    def square_off(self, source_flag="", stock_code="", exchange_code="", quantity="", price="", action="", order_type="", validity="", stoploss="", disclosed_quantity="", protection_percentage="", settlement_id="", margin_amount="", open_quantity="", cover_quantity="", product="", expiry_date="", right="", strike_price="", validity_date="", trade_password="", alias_name="", order_reference = "", position_exchange_code = "", lots="",):
            if self.api_handler:
                return self.api_handler.square_off(source_flag, stock_code, exchange_code, quantity, price, action, order_type, validity, stoploss, disclosed_quantity, protection_percentage, settlement_id, margin_amount, open_quantity, cover_quantity, product, expiry_date, right, strike_price, validity_date, trade_password, alias_name, order_reference, position_exchange_code, lots,)
        
    def get_trade_list(self, from_date="", to_date="", exchange_code="", product_type="", action="", stock_code=""):
            if self.api_handler:
                return self.api_handler.get_trade_list(from_date, to_date, exchange_code, product_type, action, stock_code)
        
    def get_trade_detail(self, exchange_code="", order_id=""):
            if self.api_handler:
                return self.api_handler.get_trade_detail(exchange_code, order_id)

    def get_names(self, exchange_code="",stock_code=""):
            if self.api_handler:
                return self.api_handler.get_names(exchange_code, stock_code)
        
    def preview_order(self, stock_code="",exchange_code="",product="",order_type="",price="",action="",quantity="",expiry_date="",right="",strike_price="",specialflag="",stoploss="",order_rate_fresh=""):
            if self.api_handler:
                return self.api_handler.preview_order(stock_code, exchange_code, product, order_type, price, action, quantity, expiry_date, right, strike_price, specialflag, stoploss, order_rate_fresh)

    def limit_calculator(self,strike_price,product_type,expiry_date,underlying,exchange_code,order_flow,stop_loss_trigger,option_type,source_flag,limit_rate,order_reference,available_quantity,market_type,fresh_order_limit):
            if self.api_handler:
                return self.api_handler.limit_calculator(strike_price,product_type,expiry_date,underlying,exchange_code,order_flow,stop_loss_trigger,option_type,source_flag,limit_rate,order_reference,available_quantity,market_type,fresh_order_limit)

    def margin_calculator(self,lists,exchange_code):
            if self.api_handler:
                return self.api_handler.margin_calculator(lists,exchange_code)
    
class ApificationBreeze():

    def __init__(self, breeze_instance):
        self.breeze = breeze_instance
        self.hostname = config.API_URL
        self.base64_session_token = base64.b64encode(
            (self.breeze.user_id + ":" + self.breeze.session_key).encode('ascii')).decode('ascii')
        
    def error_exception(self,func_name,error):
        # message = "{0}() Error: {1}".format(func_name,error)
        message = "Error in {0}(): {1}".format(func_name,error)
        raise Exception(message).with_traceback(error.__traceback__)

    def validation_error_response(self,message):
        return {
                    "Success": "", 
                    "Status": 500, 
                    "Error": message
                }

    def generate_headers(self, body):
        try:
            current_date = datetime.utcnow().isoformat()[:19] + '.000Z'
            checksum = sha256(
                (current_date+body+self.breeze.secret_key).encode("utf-8")).hexdigest()
            headers = {
                "Content-Type": "application/json",
                'X-Checksum': "token "+checksum,
                'X-Timestamp': current_date,
                'X-AppKey': self.breeze.api_key,
                'X-SessionToken': self.base64_session_token,
                'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_5_8) AppleWebKit/534.50.2 (KHTML, like Gecko) Version/5.0.6 Safari/533.22.3'
            }
            # api_logger.debug(f"Headers generated : {headers}")
            return headers
        except Exception as e:
            api_logger.error(f" Error while generating headers : {e}")
            self.error_exception(self.generate_headers.__name__,e)

    def make_request(self, method, endpoint, body, headers):
        try:
            url = self.hostname + endpoint
            if method == req_type.GET:
                res = requests.get(url=url, data=body, headers=headers)
                api_logger.debug(f"{res}")
                return res
            elif method == req_type.POST:
                res = requests.post(url=url, data=body, headers=headers)
                api_logger.debug(f"{res}")
                return res
            elif method == req_type.PUT:
                res = requests.put(url=url, data=body, headers=headers)
                api_logger.debug(f"{res}")
                return res
            elif method == req_type.DELETE:
                res = requests.delete(url=url, data=body, headers=headers)
                api_logger.debug(f"{res}")
                return res
        except Exception as e:
            api_logger.error(f" Error while making the request : {e}")
            self.error_exception(except_message.API_REQUEST_EXCEPTION.value.format(method,url),e)

    def get_customer_details(self, api_session=""):
        try:
            if api_session == "" or api_session == None:
                return self.validation_error_response(resp_message.API_SESSION_ERROR.value)
            headers = {
                "Content-Type": "application/json"
            }
            body = {
                "SessionToken": api_session,
                "AppKey": self.breeze.api_key,
            }
            body = json.dumps(body, separators=(',', ':'))
            response = self.make_request(
                req_type.GET, api_endpoint.CUST_DETAILS.value, body, headers)
            response = response.json()
            if 'Success' in response and response['Success'] != None and 'session_token' in response['Success']:
                del response['Success']['session_token']
            api_logger.debug(f"Customer Details response: {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_customer_details : {e}")
            self.error_exception(self.get_customer_details.__name__,e)

    def get_demat_holdings(self):
        try:
            body = {}
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET,api_endpoint.DEMAT_HOLDING.value, body, headers)
            response = response.json()
            api_logger.debug("Get Demat Holdings response", response)
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_demat_holdings : {e}")
            self.error_exception(self.get_demat_holdings.__name__,e)

    def get_funds(self):
        try:
            body = {}
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.FUND.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get funds response: {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_funds : {e}")
            self.error_exception(self.get_funds.__name__,e)

    def set_funds(self, transaction_type="", amount="", segment=""):
        try:
            if transaction_type == "" or transaction_type == None or amount == "" or amount == None or segment == "" or segment == None:
                if transaction_type == "" or transaction_type == None:
                    return self.validation_error_response(resp_message.BLANK_TRANSACTION_TYPE.value)
                elif amount == "" or amount == None:
                    return self.validation_error_response(resp_message.BLANK_AMOUNT.value)
                elif segment == "" or segment == None:
                    return self.validation_error_response(resp_message.BLANK_SEGMENT.value)
            elif transaction_type.lower() not in config.TRANSACTION_TYPES:
                return self.validation_error_response(resp_message.TRANSACTION_TYPE_ERROR.value)
            # elif not int(amount) > 0:
            #     return self.validation_error_response(resp_message.ZERO_AMOUNT_ERROR.value)
            if amount.isdigit():  # Check if the input does not consist only of digits
                if not int(amount) > 0:
                    return self.validation_error_response(resp_message.ZERO_AMOUNT_ERROR.value)
            else:
                return self.validation_error_response(resp_message.AMOUNT_DIGIT_ERROR.value)

            body = {
                "transaction_type": transaction_type,
                "amount": amount,
                "segment": segment
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.POST, api_endpoint.FUND.value, body, headers)
            response = response.json()
            api_logger.debug(f"Set funds response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in set_funds : {e}")
            self.error_exception(self.set_funds.__name__,e)

    def get_historical_data(self, interval="", from_date="", to_date="", stock_code="", exchange_code="", product_type="", expiry_date="", right="", strike_price=""):
        try:
            if interval == "" or interval == None:
                return self.validation_error_response(resp_message.BLANK_INTERVAL.value)
            elif interval.lower() not in config.INTERVAL_TYPES:
                return self.validation_error_response(resp_message.INTERVAL_TYPE_ERROR.value)
            elif exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif exchange_code.lower() not in config.EXCHANGE_CODES_HIST:
                return self.validation_error_response(resp_message.EXCHANGE_CODE_ERROR.value)
            elif from_date == "" or from_date == None:
                return self.validation_error_response(resp_message.BLANK_FROM_DATE.value)
            elif to_date == "" or to_date == None:
                return self.validation_error_response(resp_message.BLANK_TO_DATE.value)
            elif stock_code == "" or stock_code == None:
                return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
            elif exchange_code.lower() in ["nfo", "bfo"]:
                if product_type == "" or product_type == None:
                    return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE_NFO_BFO.value)
                elif product_type.lower() not in config.PRODUCT_TYPES_HIST:
                    return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR_NFO_BFO.value)
                elif product_type.lower() == "options" and (strike_price == "" or strike_price == None):
                    return self.validation_error_response(resp_message.BLANK_STRIKE_PRICE.value)
                elif expiry_date == "" or expiry_date == None:
                    return self.validation_error_response(resp_message.BLANK_EXPIRY_DATE.value)

            if interval == '1minute':
                interval = 'minute'
            elif interval == '1day':
                interval = 'day'
            body = {
                "interval": interval,
                "from_date": from_date,
                "to_date": to_date,
                "stock_code": stock_code,
                "exchange_code": exchange_code
            }
            if product_type != "" and product_type != None:
                body["product_type"] = product_type
            if expiry_date != "" and expiry_date != None:
                body["expiry_date"] = expiry_date
            if strike_price != "" and strike_price != None:
                body["strike_price"] = strike_price
            if right != "" and right != None:
                body["right"] = right
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(
                req_type.GET, api_endpoint.HIST_CHART.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Historical Data response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_historical_data : {e}")
            self.error_exception(self.get_historical_data.__name__,e)

    def get_historical_data_v2(self, interval="", from_date="", to_date="", stock_code="", exchange_code="", product_type="", expiry_date="", right="", strike_price=""):
        try:
            if interval == "" or interval == None:
                return self.validation_error_response(resp_message.BLANK_INTERVAL.value)
            elif interval.lower() not in config.INTERVAL_TYPES_HIST_V2:
                return self.validation_error_response(resp_message.INTERVAL_TYPE_ERROR_HIST_V2.value)
            elif exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif exchange_code.lower() not in config.EXCHANGE_CODES_HIST_V2:
                return self.validation_error_response(resp_message.EXCHANGE_CODE_HIST_V2_ERROR.value)
            elif from_date == "" or from_date == None:
                return self.validation_error_response(resp_message.BLANK_FROM_DATE.value)
            elif to_date == "" or to_date == None:
                return self.validation_error_response(resp_message.BLANK_TO_DATE.value)
            elif stock_code == "" or stock_code == None:
                return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
            elif exchange_code.lower() in config.FNO_EXCHANGE_TYPES:
                if product_type == "" or product_type == None:
                    return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE_HIST_V2.value)
                elif product_type.lower() not in config.PRODUCT_TYPES_HIST_V2:
                    return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR_HIST_V2.value)
                elif product_type.lower() == "options" and (strike_price == "" or strike_price == None):
                    return self.validation_error_response(resp_message.BLANK_STRIKE_PRICE.value)
                elif expiry_date == "" or expiry_date == None:
                    return self.validation_error_response(resp_message.BLANK_EXPIRY_DATE.value)

            url_params = {
                "interval": interval,
                "from_date": from_date,
                "to_date": to_date,
                "stock_code": stock_code,
                "exch_code": exchange_code
            }
            if product_type != "" and product_type != None:
                url_params["product_type"] = product_type
            if expiry_date != "" and expiry_date != None:
                url_params["expiry_date"] = expiry_date
            if strike_price != "" and strike_price != None:
                url_params["strike_price"] = strike_price
            if right != "" and right != None:
                url_params["right"] = right
            headers = {
                "Content-Type": "application/json",
                'X-SessionToken':self.base64_session_token,
                'apikey':self.breeze.api_key
            }
            url = config.BREEZE_NEW_URL + api_endpoint.HIST_CHART.value
            response = requests.get(url=url, params=url_params, headers=headers)
            response = response.json()
            api_logger.debug("Get Historical data V2 response", response)
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_historical_data_v2 : {e}")
            self.error_exception(self.get_historical_data_v2.__name__,e)

    def add_margin(self, product_type="", stock_code="", exchange_code="", settlement_id="", add_amount="", margin_amount="", open_quantity="", cover_quantity="", category_index_per_stock="", expiry_date="", right="", contract_tag="", strike_price="", segment_code=""):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif product_type != "" and product_type != None and product_type.lower() not in config.PRODUCT_TYPES:
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif right != "" and right != None and right.lower() not in config.RIGHT_TYPES:
                return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)

            body = {
                "exchange_code": exchange_code
            }
            if product_type != "" and product_type != None:
                body["product_type"] = product_type
            if stock_code != "" and stock_code != None:
                body["stock_code"] = stock_code
            if cover_quantity != "" and cover_quantity != None:
                body["cover_quantity"] = cover_quantity
            if category_index_per_stock != "" and category_index_per_stock != None:
                body["category_index_per_stock"] = category_index_per_stock
            if contract_tag != "" and contract_tag != None:
                body["contract_tag"] = contract_tag
            if margin_amount != "" and margin_amount != None:
                body["margin_amount"] = margin_amount
            if expiry_date != "" and expiry_date != None:
                body["expiry_date"] = expiry_date
            if right != "" and right != None:
                body["right"] = right
            if strike_price != "" and strike_price != None:
                body["strike_price"] = strike_price
            if segment_code != "" and segment_code != None:
                body["segment_code"] = segment_code
            if settlement_id != "" and settlement_id != None:
                body["settlement_id"] = settlement_id
            if add_amount != "" and add_amount != None:
                body["add_amount"] = add_amount
            if open_quantity != "" and open_quantity != None:
                body["open_quantity"] = open_quantity
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.POST, api_endpoint.MARGIN.value, body, headers)
            response = response.json()
            api_logger.debug(f"Add Margin response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in add_margin : {e}")
            self.error_exception(self.add_margin.__name__,e)

    def get_margin(self, exchange_code=""):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)

            body = {
                "exchange_code": exchange_code
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET,  api_endpoint.MARGIN.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Margin response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_margin : {e}")
            self.error_exception(self.get_margin.__name__,e)

    def get_order_detail(self, exchange_code, order_id):
        try:
            if exchange_code == "" or exchange_code == None or order_id == "" or order_id == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif order_id == "" or order_id == None:
                    return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)

            body = {
                "exchange_code": exchange_code,
                "order_id": order_id
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Order Detail response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_order_detail : {e}")
            self.error_exception(self.get_order_detail.__name__,e)

    def get_order_list(self, exchange_code, from_date, to_date):
        try:
            if exchange_code == "" or exchange_code == None or from_date == "" or from_date == None or to_date == "" or to_date == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif from_date == "" or from_date == None:
                    return self.validation_error_response(resp_message.BLANK_FROM_DATE.value)
                elif to_date == "" or to_date == None:
                    return self.validation_error_response(resp_message.BLANK_TO_DATE.value)

            body = {
                "exchange_code": exchange_code,
                "from_date": from_date,
                "to_date": to_date
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Order List response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_order_list : {e}")
            self.error_exception(self.get_order_list.__name__,e)

    def cancel_order(self, exchange_code, order_id):
        try:
            if exchange_code == "" or exchange_code == None or order_id == "" or order_id == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif order_id == "" or order_id == None:
                    return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)

            body = {
                "exchange_code": exchange_code,
                "order_id": order_id
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.DELETE, api_endpoint.ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"Cancel Order response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in cancel_order : {e}")
            self.error_exception(self.cancel_order.__name__,e)

    def gtt_three_leg_place_order(self, exchange_code="", stock_code="", product="", quantity="", expiry_date="", right="", strike_price="", gtt_type="", fresh_order_action="", fresh_order_price="", fresh_order_type="",index_or_stock="", trade_date="", order_details=[]):
        try:
            if stock_code == "" or stock_code == None or exchange_code == "" or exchange_code == None or product == "" or product == None:
                if stock_code == "" or stock_code == None:
                    return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
                elif exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif product == "" or product == None:
                    return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE.value)
            elif product.lower() not in config.PRODUCT_TYPES:
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif right != "" and right != None and right.lower() not in config.RIGHT_TYPES:
                return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)
            elif quantity == "" or quantity == None:
                return self.validation_error_response(resp_message.BLANK_QUANTITY.value) 
            elif expiry_date == "" or expiry_date == None:
                return self.validation_error_response(resp_message.BLANK_EXPIRY_DATE.value)
            
                        # -------- AGGRESSIVE --------
            if fresh_order_type.lower() == "market":
                final_price, err = self.get_aggressive_limit_price(
                    stock_code, exchange_code, product, fresh_order_action,
                    right, expiry_date, strike_price
                )
                if err:
                    return self.validation_error_response(err)

                api_logger.debug(f"[PLACE] Market -- Limit | Price: {final_price}")

                fresh_order_price = final_price
                fresh_order_type = "limit"

            body = {
                "exchange_code": exchange_code,
                "stock_code": stock_code,
                "product" : product,
                "quantity" : quantity,
                "expiry_date" : expiry_date,
                "right" : right,
                "strike_price" : strike_price,
                "gtt_type" : gtt_type,
                "fresh_order_action" : fresh_order_action,
                "fresh_order_price" : fresh_order_price,
                "fresh_order_type": fresh_order_type,
                "index_or_stock" : index_or_stock,
                "trade_date" : trade_date,
                "order_details" :order_details
            }
            if strike_price != ""  and strike_price != None:
                body["strike_price"] = strike_price
            if gtt_type != "" and gtt_type != None:
                body["gtt_type"] = gtt_type
            if fresh_order_action != "" and fresh_order_action != None:
                body["fresh_order_action"] = fresh_order_action
            if fresh_order_price != "" and fresh_order_price != None:
                body["fresh_order_price"] = fresh_order_price
            if fresh_order_type != "" and fresh_order_type != None:
                body["fresh_order_type"] = fresh_order_type
            
            body = json.dumps(body, separators=(',' , ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.POST,api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT Three leg Place Order response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_three_leg_place_order : {e}")
            self.error_exception(self.gtt_three_leg_place_order.__name__,e)

    def gtt_order_book(self, exchange_code="", from_date="", to_date=""):
        try:
            if exchange_code == "" or exchange_code == None or from_date == "" or from_date == None or to_date == "" or to_date == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif from_date == "" or from_date == None:
                    return self.validation_error_response(resp_message.BLANK_FROM_DATE.value)
                elif to_date == "" or to_date == None:
                    return self.validation_error_response(resp_message.BLANK_TO_DATE.value)

            body = {
                "exchange_code": exchange_code,
                "from_date": from_date,
                "to_date": to_date
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT order Book response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_order_book : {e}")
            self.error_exception(self.gtt_order_book.__name__,e) 

    def gtt_three_leg_modify_order(self,exchange_code ="", gtt_order_id="", gtt_type="", order_details=[]):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            if gtt_order_id == "" or gtt_order_id == None:
                return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)
            if gtt_type.lower() not in config.GTT_ORDER_TYPES:
                return self.validation_error_response(resp_message.GTT_TYPE_ERROR_THREE_LEG.value)
            
            body = {
                "exchange_code" : exchange_code,
                "gtt_order_id" : gtt_order_id,
                "gtt_type" :gtt_type,
                "order_details" : order_details
            }
            
            if exchange_code != "" and exchange_code != None:
                body["exchange_code"] = exchange_code
            if gtt_order_id != "" and gtt_order_id != None:
                body["gtt_order_id"] = gtt_order_id
            if gtt_type != "" and gtt_type != None:
                body["gtt_type"] = gtt_type
            
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.PUT, api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT Three Leg Modify order response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_three_leg_modify_order : {e}")
            self.error_exception(self.gtt_three_leg_modify_order.__name__,e)

    def gtt_three_leg_cancel_order(self,exchange_code, gtt_order_id):
        try:
            if exchange_code == "" or exchange_code == None or gtt_order_id == "" or gtt_order_id == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif gtt_order_id == "" or gtt_order_id == None:
                    return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)

            body = {
                "exchange_code": exchange_code,
                "gtt_order_id": gtt_order_id
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.DELETE, api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT Three leg Cancel Ordee response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_three_leg_cancel_order : {e}")
            self.error_exception(self.gtt_three_leg_cancel_order.__name__,e)
   
    def gtt_single_leg_place_order(self, exchange_code="", stock_code="", product="", quantity="", expiry_date="", right="", strike_price="", gtt_type="",index_or_stock="", trade_date="", order_details=[]):
        try:
            if stock_code == "" or stock_code == None or exchange_code == "" or exchange_code == None or product == "" or product == None:
                if stock_code == "" or stock_code == None:
                    return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
                elif exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif product == "" or product == None:
                    return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE.value)
            elif product.lower() not in config.PRODUCT_TYPES:
                    return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif right != "" and right != None and right.lower() not in config.RIGHT_TYPES:
                    return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)
            elif quantity == "" or quantity == None:
                    return self.validation_error_response(resp_message.BLANK_QUANTITY.value) 
            elif expiry_date == "" or expiry_date == None:
                return self.validation_error_response(resp_message.BLANK_EXPIRY_DATE.value)
 
            body = {
                    "exchange_code": exchange_code,
                    "stock_code": stock_code,
                    "product" : product,
                    "quantity" : quantity,
                    "expiry_date" : expiry_date,
                    "right" : right,
                    "strike_price" : strike_price,
                    "gtt_type" : gtt_type,
                    "index_or_stock" : index_or_stock,
                    "trade_date" : trade_date,
                    "order_details" :order_details
                }
            if strike_price != ""  and strike_price != None:
                body["strike_price"] = strike_price
            if gtt_type != "" and gtt_type != None:
                body["gtt_type"] = gtt_type
                
            body = json.dumps(body, separators=(',' , ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.POST,api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT Single Leg Place order response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_single_leg_place_order : {e}")
            self.error_exception(self.gtt_single_leg_place_order.__name__,e)
    
    def gtt_single_leg_cancel_order(self, exchange_code="", gtt_order_id="" ):
        try:
            if exchange_code == "" or exchange_code == None or gtt_order_id == "" or gtt_order_id == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif gtt_order_id == "" or gtt_order_id == None:
                    return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)

            body = {
                "exchange_code": exchange_code,
                "gtt_order_id": gtt_order_id
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.DELETE, api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT Single Leg Cancel Order  response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_single_leg_cancel_order : {e}")     
            self.error_exception(self.gtt_single_leg_cancel_order.__name__,e)

    def gtt_single_leg_modify_order(self,exchange_code ="", gtt_order_id="", gtt_type="", order_details=[]):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            if gtt_order_id == "" or gtt_order_id == None:
                return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)
            if gtt_type != "single":
                return self.validation_error_response(resp_message.GTT_TYPE_ERROR_SINGLE_LEG.value)
            
            body = {
                "exchange_code" : exchange_code,
                "gtt_order_id" : gtt_order_id,
                "gtt_type" :gtt_type,
                "order_details" : order_details
            }
            if exchange_code != "" and exchange_code != None:
                body["exchange_code"] = exchange_code
            if gtt_order_id != "" and gtt_order_id != None:
                body["gtt_order_id"] = gtt_order_id
            if gtt_type != "" and gtt_type != None:
                body["gtt_type"] = gtt_type
            
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.PUT, api_endpoint.GTT_ORDER.value, body, headers)
            response = response.json()
            api_logger.debug(f"GTT Single leg Modify order response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in gtt_single_leg_modify_order : {e}")
            self.error_exception(self.gtt_single_leg_modify_order.__name__,e)

    def get_portfolio_holdings(self, exchange_code, from_date, to_date, stock_code, portfolio_type):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)

            body = {
                "exchange_code": exchange_code,
            }
            if from_date != "" and from_date != None:
                body["from_date"] = from_date
            if to_date != "" and to_date != None:
                body["to_date"] = to_date
            if stock_code != "" and stock_code != None:
                body["stock_code"] = stock_code
            if portfolio_type != "" and portfolio_type != None:
                body["portfolio_type"] = portfolio_type
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(
                req_type.GET, api_endpoint.PORTFOLIO_HOLDING.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Portfolio Holdings response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_portfolio_holdings : {e}")
            self.error_exception(self.get_portfolio_holdings.__name__,e)

    def get_portfolio_positions(self):
        try:
            body = {}
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(
                req_type.GET, api_endpoint.PORTFOLIO_POSITION.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Portfolio Positions response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_portfolio_positions : {e}")
            self.error_exception(self.get_portfolio_positions.__name__,e)

    def get_quotes(self, stock_code, exchange_code, expiry_date, product_type, right, strike_price):
        try:
            if exchange_code == "" or exchange_code == None or stock_code == "" or stock_code == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                if stock_code == "" or stock_code == None:
                    return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
            elif product_type != "" and product_type != None and product_type.lower() not in config.PRODUCT_TYPES:
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif right != "" and right != None and right.lower() not in config.RIGHT_TYPES:
                return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)

            body = {
                "stock_code": stock_code,
                "exchange_code": exchange_code
            }
            if expiry_date != "" and expiry_date != None:
                body["expiry_date"] = expiry_date
            if product_type != "" and product_type != None:
                body["product_type"] = product_type
            if right != "" and right != None:
                body["right"] = right
            if strike_price != "" and strike_price != None:
                body["strike_price"] = strike_price
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.QUOTE.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Quotes response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_quotes : {e}")
            self.error_exception(self.get_quotes.__name__,e)

    def get_option_chain_quotes(self,stock_code, exchange_code, expiry_date, product_type, right, strike_price):
        try:
            if exchange_code == "" or exchange_code is None or exchange_code.lower() not in ["nfo", "bfo"]:
                return self.validation_error_response(resp_message.OPT_CHAIN_EXCH_CODE_ERROR.value)
            elif product_type=="" or product_type== None:
                return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE_NFO_BFO.value)
            elif product_type.lower()!="futures" and product_type.lower()!="options":
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR_NFO_BFO.value)
            elif stock_code=="" or stock_code==None:
                return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
            elif product_type.lower() == 'options':
                if((expiry_date=="" or expiry_date==None)  and (strike_price=="" or strike_price==None) and (right=="" or right==None)):
                    return self.validation_error_response(resp_message.NFO_FIELDS_MISSING_ERROR.value)
                elif((expiry_date!="" and expiry_date!=None) and (strike_price=="" or  strike_price==None) and (right=="" or right==None)):
                    return self.validation_error_response(resp_message.BLANK_RIGHT_STRIKE_PRICE.value)
                elif((expiry_date == "" or expiry_date == None) and (strike_price!="" or strike_price!=None) and (right=="" or right == None)):
                    return self.validation_error_response(resp_message.BLANK_RIGHT_EXPIRY_DATE.value)
                elif((expiry_date=="" or expiry_date==None) and (strike_price=="" or strike_price==None) and (right!=None or right!="")):
                    return self.validation_error_response(resp_message.BLANK_EXPIRY_DATE_STRIKE_PRICE.value)
                elif((right!="" and right!=None) and (right.lower()!="call" and right.lower()!="put" and right.lower()!="others")):
                    return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)

            body = {
                "stock_code": stock_code,
                "exchange_code": exchange_code
            }
            if expiry_date != "" and expiry_date != None:
                body["expiry_date"] = expiry_date
            if product_type != "" and product_type != None:
                body["product_type"] = product_type
            if right != "" and right != None:
                body["right"] = right
            if strike_price != "" and strike_price != None:
                body["strike_price"] = strike_price
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.OPT_CHAIN.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Option chain Quotes response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_option_chain_quotes : {e}")
            self.error_exception(self.get_option_chain_quotes.__name__,e)

    def get_trade_list(self, from_date, to_date, exchange_code, product_type, action, stock_code):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif product_type != "" and product_type != None and product_type.lower() not in config.PRODUCT_TYPES:
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif action != "" and action != None and action.lower() not in config.ACTION_TYPES:
                return self.validation_error_response(resp_message.ACTION_TYPE_ERROR.value)

            body = {
                "exchange_code": exchange_code,
            }
            if from_date != "" and from_date != None:
                body["from_date"] = from_date
            if to_date != "" and to_date != None:
                body["to_date"] = to_date
            if product_type != "" and product_type != None:
                body["product_type"] = product_type
            if action != "" and action != None:
                body["action"] = action
            if stock_code != "" and stock_code != None:
                body["stock_code"] = stock_code
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.TRADE.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Trade List response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_trade_list : {e}")
            self.error_exception(self.get_trade_list.__name__s,e)

    def get_trade_detail(self, exchange_code, order_id):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif order_id == "" or order_id == None:
                return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)
 
            body = {
                "exchange_code": exchange_code,
                "order_id": order_id
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, api_endpoint.TRADE.value, body, headers)
            response = response.json()
            api_logger.debug(f"Get Trade Detail response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in get_trade_detail : {e}")
            self.error_exception(self.get_trade_detail.__name__,e)
    
    def get_names(self, exchange_code, stock_code):
        try:
            lexchange_code = exchange_code.lower()
            stock_code = stock_code.upper()
            mapper_exchangecode_to_file = config.ISEC_NSE_CODE_MAP_FILE
            required_file = zip.open(mapper_exchangecode_to_file.get(lexchange_code))
            dataframe = pd.read_csv(required_file, sep=',', engine='python')
            dataframe.columns = [str(col).strip().strip('"').strip() for col in dataframe.columns]
            df2 = dataframe[(dataframe['ExchangeCode'] == stock_code) | (dataframe['ShortName'] == stock_code)]
            if(len(df2)==0):
                return self.validation_error_response(except_message.ISEC_NSE_STOCK_MAP_EXCEPTION.value)
            requiredresult = df2[['ShortName','ExchangeCode','Token','CompanyName']]
    
            isec_stock = requiredresult['ShortName'].to_string().split()[1]
            token = " ".join(requiredresult['Token'].to_string().split()[1:])
            exchange = requiredresult['ExchangeCode'].to_string()
            compname = " ".join(requiredresult['CompanyName'].to_string().split()[1:])
            if(" " in exchange):
                exchange = " ".join(exchange.split()[1:])

            result = {
                    'exchange_code':exchange_code,
                    'exchange_stock_code': exchange,
                    'isec_stock_code':isec_stock,
                    'isec_token': token,
                    'company name':compname,
                    'isec_token_level1':str('4.1!') + str(token),
                    'isec_token_level2':str('4.2!') + str(token)
                }
            api_logger.debug(f"Get Names response : {result}")
            return result
        except Exception as e:
            api_logger.error(f"Exception in get_names : {e}")
            self.error_exception(self.get_names.__name__,e)

    def limit_calculator(self,strike_price,product_type,expiry_date,underlying,exchange_code,order_flow,stop_loss_trigger,option_type,source_flag,limit_rate,order_reference,available_quantity,market_type,fresh_order_limit):
        try:
            if exchange_code == "" or exchange_code == None:
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif strike_price == "" or strike_price == None:
                return self.validation_error_response(resp_message.BLANK_STRIKE_PRICE.value)
            elif product_type == "" or product_type == None:
                return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE_NFO_BFO.value)
            elif underlying == "" or underlying == None:
                return self.validation_error_response(resp_message.UNDER_LYING_ERROR.value)
            elif order_flow == "" or order_flow == None:
                return self.validation_error_response(resp_message.ORDER_FLOW.value)
            
            elif stop_loss_trigger == "" or stop_loss_trigger == None:
                return self.validation_error_response(resp_message.STOP_LOSS_TRIGGER.value)
                
            elif option_type == "" or option_type == None:
                return self.validation_error_response(resp_message.OPTION_TYPE.value)
            elif source_flag == "" or source_flag == None:
                return self.validation_error_response(resp_message.SOURCE_FLAG.value)
            
            elif market_type == "" or market_type == None:
                return self.validation_error_response(resp_message.MARKET_TYPE.value)
                
            elif fresh_order_limit == "" or fresh_order_limit == None:
                return self.validation_error_response(resp_message.FRESH_ORDER_LIMIT.value)
            body = {                                                                                     
                "strike_price": strike_price,                                    
                "product_type":product_type,                 
                "expiry_date": expiry_date,
                "underlying" : underlying,
                "exchange_code":exchange_code,
                "order_flow" :order_flow,
                "stop_loss_trigger":stop_loss_trigger,
                "option_type":option_type,
                "source_flag" : source_flag,
                "limit_rate" : limit_rate,
                "order_reference": order_reference,
                "available_quantity":available_quantity,
                "market_type": market_type,
                "fresh_order_limit":fresh_order_limit
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.POST, api_endpoint.LIMIT_CALCULATOR.value, body, headers)
            response = response.json()
            api_logger.debug(f"Limit Calculator response : {response}")
            return response
            
        except Exception as e:
            api_logger.error(f"Exception in limit_calculator : {e}")
            self.error_exception(self.limit_calculator.__name__, e)
        
    def margin_calculator(self,lists,exchange_code):
        try:
            body = {
                "list_of_positions" : lists,
                "exchange_code" : exchange_code
            }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.POST, api_endpoint.MARGIN_CALULATOR.value , body, headers)
            response = response.json()
            api_logger.debug(f"Margin Calculator response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in margin_calculator : {e}")
            self.error_exception(self.margin_calculator.__name__, e)
            
    def preview_order(self,stock_code="",exchange_code="",product="",order_type="",price="",action="",quantity="",expiry_date="",right="",strike_price="",specialflag="",stoploss="",order_rate_fresh=""):
        try:
            if exchange_code == "" or exchange_code == None :
                return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
            elif product=="" or product == None:
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif stock_code=="" or stock_code==None:
                return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
            elif order_type == "" or order_type == None:
                return self.validation_error_response(resp_message.BLANK_ORDER_TYPE.value)
            elif action=="" or action == None:
                return self.validation_error_response(resp_message.BLANK_ACTION.value)
            elif right != "" and right != None and right.lower() not in config.RIGHT_TYPES:
                return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)

            body = {
                "stock_code": stock_code,
                "exchange_code": exchange_code,
                "product": product,
                "order_type": order_type,
                "price": price,
                "action": action,
                "quantity": quantity,
                "expiry_date": expiry_date,
                "right": right,
                "strike_price": strike_price,
                "specialflag" : specialflag,
                "stoploss": stoploss,
                "order_rate_fresh": order_rate_fresh
                }
            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)
            response = self.make_request(req_type.GET, "preview_order", body, headers)
            response = response.json()
            api_logger.debug(f"Preview order response : {response}")
            return response
        except Exception as e:
            api_logger.error(f"Exception in preview_order : {e}")
            self.error_exception(self.preview_order.__name__,e)

    def tick_size_calculation(self, stock_code,product,exchange_code):
        stock_code = stock_code.upper()
        product = product.lower()
        exchange_code = exchange_code.upper()  

        if exchange_code in ["NSE", "NFO"]:
            if stock_code.upper() in config.AGGRESSIVE_LIMIT_INDICES:
                    if product.lower() == "options":
                        return 0.05
                    elif product.lower() == "futures":
                        if self.ltp < 15000:
                            return 0.05
                        elif self.ltp >= 15000 and self.ltp < 30000:
                            return 0.10
                        elif self.ltp >= 30000:
                            return 0.20
            else:
                if product.lower() == "futures" or product.lower() == "cash":
                    if self.ltp < 250:
                        return 0.01
                    elif self.ltp >= 250 and self.ltp < 1000:
                        return 0.05
                    elif self.ltp >= 1000 and self.ltp < 5000:
                        return 0.10
                    elif self.ltp >= 5000 and self.ltp < 10000:
                        return 0.50
                    elif self.ltp >= 10000 and self.ltp < 20000:
                        return 1
                    elif self.ltp >= 20000:
                        return 5
                elif product.lower() == "options": 
                    return 0.05
        elif exchange_code in ["BSE", "BFO"]:
            if stock_code in config.AGGRESSIVE_LIMIT_INDICES:
                return 0.05
            else:
                if self.ltp <= 100:
                    return 0.01
                elif self.ltp > 100:
                    return 0.05   
        
    def get_aggressive_limit_price(self, stock_code="", exchange_code="", product="",
                                   action="", right="", expiry_date="", strike_price="", fresh_order_action=""):
        try:
            quotes = self.get_quotes(stock_code=stock_code,exchange_code=exchange_code, product_type=product,
                                    right=right, expiry_date=expiry_date, strike_price=strike_price)
            
            data = quotes.get('Success', [])
            if not data:
                return None, "Quotes not available"

            if exchange_code.lower()== "bse":
                q = data[1]
            else:
                q = data[0]

            self.ltp = q['ltp']
            upper_ckt = q['upper_circuit']
            lower_ckt = q['lower_circuit']
            exchange_code = q['exchange_code']

            if product.lower() == "options":
                percent, min_diff = 10, 5
            elif product.lower() == "futures":
                percent, min_diff = 1.5, 0.05
            elif product.lower() == "cash":
                percent, min_diff = 3, 0.05
            else:
                return None, "Invalid product"
            
            percent_price = (self.ltp * percent/100)

            if percent_price >= min_diff:
                if action.lower() == "buy" or fresh_order_action.lower() == "buy":
                    price = self.ltp + percent_price
                elif action.lower() == "sell" or fresh_order_action.lower() == "sell":
                    price = self.ltp - percent_price
            elif percent_price < min_diff:
                if action.lower() == "buy" or fresh_order_action.lower() == "buy":
                    price = self.ltp + min_diff
                elif action.lower() == "sell" or fresh_order_action.lower() == "sell":
                    price = self.ltp - min_diff

            DPR_price = max(lower_ckt, min(price, upper_ckt))

            tick_size = self.tick_size_calculation(stock_code=stock_code,product=product,exchange_code=exchange_code)
            api_logger.debug(f"Tick size for {stock_code} with product {product} and ltp {self.ltp} is {tick_size}")
            final_price = round(DPR_price / tick_size) * tick_size
            api_logger.debug(f"Aggressive limit price : {final_price}")

            return final_price, None

        except Exception as e:
            api_logger.error(f"Aggressive price error: {e}")
            return None, str(e)

    def place_order(self, stock_code="", exchange_code="", product="", action="", order_type="", quantity="", price="", validity="",
                stoploss="", validity_date="", disclosed_quantity="", expiry_date="", right="", strike_price="", user_remark="",
                order_type_fresh="", order_rate_fresh="", settlement_id="", order_segment_code="", lots=""):

        try:
            if stock_code == "" or stock_code == None or exchange_code == "" or exchange_code == None or product == "" or product == None or action == "" or action == None or order_type == "" or order_type == None or price == "" or price == None or action == "" or action == None:
                if stock_code == "" or stock_code == None:
                    return self.validation_error_response(resp_message.BLANK_STOCK_CODE.value)
                elif exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif product == "" or product == None:
                    return self.validation_error_response(resp_message.BLANK_PRODUCT_TYPE.value)
                elif action == "" or action == None:
                    return self.validation_error_response(resp_message.BLANK_ACTION.value)
                elif order_type == "" or order_type == None:
                    return self.validation_error_response(resp_message.BLANK_ORDER_TYPE.value)
                # elif quantity == "" or quantity == None:
                #     return self.validation_error_response(resp_message.BLANK_QUANTITY.value)
                elif validity == "" or validity == None:
                    return self.validation_error_response(resp_message.BLANK_VALIDITY.value)
            elif product.lower() not in config.PRODUCT_TYPES:
                return self.validation_error_response(resp_message.PRODUCT_TYPE_ERROR.value)
            elif action.lower() not in config.ACTION_TYPES:
                return self.validation_error_response(resp_message.ACTION_TYPE_ERROR.value)
            elif product.lower() == "mtf" and action.lower() == "sell":
                return self.validation_error_response(resp_message.MTF_SELL_NOT_ALLOWED.value)
            elif order_type.lower() not in config.ORDER_TYPES:
                return self.validation_error_response(resp_message.ORDER_TYPE_ERROR.value)
            elif validity.lower() not in config.VALIDITY_TYPES:
                return self.validation_error_response(resp_message.VALIDITY_TYPE_ERROR.value)
            elif right != "" and right != None and right.lower() not in config.RIGHT_TYPES:
                return self.validation_error_response(resp_message.RIGHT_TYPE_ERROR.value)
            if exchange_code.lower() in ["mcx"]:
                if lots == "" or lots == None:
                    return self.validation_error_response(resp_message.BLANK_LOTS.value)
            elif exchange_code.lower() in ["ndx"]:
                return self.validation_error_response(resp_message.CURRENCY_NOT_ALLOWED.value)
            else:
                if quantity == "" or quantity == None:
                    return self.validation_error_response(resp_message.BLANK_QUANTITY.value)
                
            # -------- AGGRESSIVE --------
            if order_type.lower() == "market":
                final_price, err = self.get_aggressive_limit_price(
                    stock_code, exchange_code, product, action,
                    right, expiry_date, strike_price
                )
                if err:
                    return self.validation_error_response(err)

                api_logger.debug(f"[PLACE] Market -- Limit | Price: {final_price}")

                price = final_price
                order_type = "limit"

            # -------- BODY --------
            body = {
                "stock_code": stock_code,
                "exchange_code": exchange_code.upper(),
                "product": product,
                "action": action,
                "order_type": order_type,
                "quantity": quantity,
                "price": price,
                "validity": validity,
                "settlement_id": settlement_id,
                "order_segment_code": order_segment_code,
                "lots": lots,
                "user_remark": user_remark
            }

            if stoploss != "" and stoploss != None:
                body["stoploss"] = stoploss
            if validity_date != "" and validity_date != None:
                body["validity_date"] = validity_date
            if disclosed_quantity != "" and disclosed_quantity != None:
                body["disclosed_quantity"] = disclosed_quantity
            if expiry_date != "" and expiry_date != None:
                body["expiry_date"] = expiry_date
            if right != "" and right != None:
                body["right"] = right
            if strike_price != "" and strike_price != None:
                body["strike_price"] = strike_price
            if order_type_fresh != "" and order_type_fresh != None:
                body["order_type_fresh"] = order_type_fresh
            if order_rate_fresh != "" and order_rate_fresh != None:
                body["order_rate_fresh"] = order_rate_fresh

            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)

            response = self.make_request(req_type.POST, api_endpoint.ORDER.value, body, headers).json()

            api_logger.debug(f"Place Order response : {response}")
            return response

        except Exception as e:
            api_logger.error(f"Exception in place_order : {e}")
            self.error_exception(self.place_order.__name__, e)   

    def modify_order(self, order_id, exchange_code, order_type, stoploss, quantity, price, validity, disclosed_quantity, validity_date):

        try:
            if exchange_code == "" or exchange_code == None or order_id == "" or order_id == None:
                if exchange_code == "" or exchange_code == None:
                    return self.validation_error_response(resp_message.BLANK_EXCHANGE_CODE.value)
                elif order_id == "" or order_id == None:
                    return self.validation_error_response(resp_message.BLANK_ORDER_ID.value)
            elif order_type != "" and order_type != None and order_type.lower() not in config.ORDER_TYPES:
                return self.validation_error_response(resp_message.ORDER_TYPE_ERROR.value)
            elif validity != "" and validity != None and validity.lower() not in config.VALIDITY_TYPES:
                return self.validation_error_response(resp_message.VALIDITY_TYPE_ERROR.value)

            # -------- FETCH ORDER --------
            order_data = self.get_order_detail(exchange_code, order_id)
            data = order_data.get("Success", [])

            if not data:
                return self.validation_error_response("Order not found")

            order = data[0]
            status = order.get("status", "").lower()

            # -------- STATUS CHECK --------
            if status not in ["ordered", "requested", "partially executed"]:
                return self.validation_error_response("Order has already been executed and cannot be modified.")

            # -------- EXTRACT ORIGINAL --------
            stock_code = order.get("stock_code")
            product = order.get("product_type")
            action = order.get("action")
            expiry_date = order.get("expiry_date")
            right = order.get("right")
            strike_price = order.get("strike_price")

            original_values = {
                "order_type": order.get("order_type"),
                "price": order.get("price"),
                "quantity": order.get("quantity")
            }

            # -------- AGGRESSIVE --------
            if order_type and order_type.lower() == "market":
                final_price, err = self.get_aggressive_limit_price(
                    stock_code, exchange_code, product, action,
                    right, expiry_date, strike_price
                )
                if err:
                    return self.validation_error_response(err)

                price = final_price
                order_type = "limit"

            # -------- LOG CHANGES --------
            modified_values = {
                "order_type": order_type,
                "price": price,
                "quantity": quantity
            }

            api_logger.debug(f"[MODIFY] Original: {original_values}")
            api_logger.debug(f"[MODIFY] Modified: {modified_values}")

            # -------- BODY --------
            body = {
                "order_id": order_id,
                "exchange_code": exchange_code
            }

            if order_type != "" and order_type != None:
                body["order_type"] = order_type
            if stoploss != "" and stoploss != None:
                body["stoploss"] = stoploss
            if quantity != "" and quantity != None:
                body["quantity"] = quantity
            if price != "" and price != None:
                body["price"] = price
            if validity != "" and validity != None:
                body["validity"] = validity
            if disclosed_quantity != "" and disclosed_quantity != None:
                body["disclosed_quantity"] = disclosed_quantity
            if validity_date != "" and validity_date != None:
                body["validity_date"] = validity_date

            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)

            response = self.make_request(req_type.PUT, api_endpoint.ORDER.value, body, headers).json()

            api_logger.debug(f"Modify Order response : {response}")
            return response

        except Exception as e:
            api_logger.error(f"Exception in modify_order : {e}")
            self.error_exception(self.modify_order.__name__, e)

    def square_off(self, source_flag, stock_code, exchange_code, quantity, price,action, order_type, validity, stoploss, disclosed_quantity,
               protection_percentage, settlement_id, margin_amount,open_quantity, cover_quantity, product, expiry_date, right,
               strike_price, validity_date, trade_password, alias_name, order_reference, position_exchange_code, lots, order_id=None):

        try:
            # -------- FETCH ORDER (OPTIONAL) --------
            if order_id:
                order_data = self.get_order_detail(exchange_code, order_id)
                data = order_data.get("Success", [])

                if data:
                    order = data[0]

                    # Reverse action
                    original_action = order.get("action", "").lower()
                    action = "sell" if original_action == "buy" else "buy"

                    api_logger.debug(f"[SQUARE OFF] Action: {original_action} -- {action}")
                else:
                    return self.validation_error_response("Order not found")

            # -------- AGGRESSIVE --------
            if order_type.lower() == "market":
                final_price, err = self.get_aggressive_limit_price(
                    stock_code, exchange_code, product, action,
                    right, expiry_date, strike_price
                )
                if err:
                    return self.validation_error_response(err)

                price = final_price
                order_type = "limit"

            # -------- LOG --------
            api_logger.debug(f"[SQUARE OFF] Final Action: {action}, Price: {price}")

            # -------- BODY --------
            body = {
                "source_flag": source_flag,
                "stock_code": stock_code,
                "exchange_code": exchange_code,
                "quantity": quantity,
                "price": price,
                "action": action,
                "order_type": order_type,
                "validity": validity,
                "stoploss_price": stoploss,
                "disclosed_quantity": disclosed_quantity,
                "protection_percentage": protection_percentage,
                "settlement_id": settlement_id,
                "margin_amount": margin_amount,
                "open_quantity": open_quantity,
                "cover_quantity": cover_quantity,
                "product_type": product,
                "expiry_date": expiry_date,
                "right": right,
                "strike_price": strike_price,
                "validity_date": validity_date,
                "alias_name": alias_name,
                "trade_password": trade_password,
                "order_reference": order_reference,
                "position_exchange_code": position_exchange_code,
                "lots": lots
            }

            body = json.dumps(body, separators=(',', ':'))
            headers = self.generate_headers(body)

            response = self.make_request(req_type.POST, api_endpoint.SQUARE_OFF.value, body, headers).json()

            api_logger.debug(f"Square off response : {response}")
            return response

        except Exception as e:
            api_logger.error(f"Exception in square_off : {e}")
            self.error_exception(self.square_off.__name__, e)