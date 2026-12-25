from datetime import datetime, timedelta
import requests
import os
from bs4 import BeautifulSoup
import locale
from dateutil import relativedelta
import telegram_send
import paho.mqtt.publish as paho_publisher
import argparse

import logging
from logging.handlers import TimedRotatingFileHandler
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s',
                    datefmt='%Y-%m-%d %H:%M',
                    handlers=[TimedRotatingFileHandler('afvalwijzer.log', 
                                                        when='d',
                                                        interval=30,
                                                        backupCount=1,
                                                        encoding = 'utf-8')
                              ]
                    )


URL = os.environ["URL"]
CATEGORIES = ["gft", "papier"]
NO_DATE = "unknown" # mqtt payload for a category without an upcoming date
TELEGRAM_CONF = "telegram-send.conf" # generate the conf file: telegram-send --configure --config <name>.conf

# below environment variables would be set if script is started with --pub2mqtt
MQTT_SERVER = os.getenv("MQTT_SERVER")
MQTT_SERVER_PORT = os.getenv("MQTT_SERVER_PORT") or 1883
MQTT_TOPIC = os.getenv("MQTT_TOPIC")

class Afvalwijzer():

    # list object to store the parsed collection dates
    collection_dates = list()

    # is publishing to mqtt requested?
    pub2mqtt = False
    mqtt_msgs = list()


    def __init__(self, pub2mqtt = False) -> None:
        if pub2mqtt:
            self.pub2mqtt = True


    def parse_date(self, date_str: str) -> datetime:
        # save the current locale
        old_loc = locale.getlocale(locale.LC_TIME)

        # date format is in NL locale and we set same for the runtime to be able to parse it
        # make sure locale is installed on the machine where script would run
        locale.setlocale(locale.LC_TIME, 'nl_NL.UTF-8')

        # date = 'dinsdag 30 november 2011'
        format = '%A %d %B %Y'
        retval = datetime.strptime(date_str, format).date()

        # switch back to original locale
        locale.setlocale(locale.LC_TIME, old_loc)
        return retval



    def parse_webpage(self, soup: BeautifulSoup, month_year: tuple[str, int], category: str):
        res = soup.select(f"div#{month_year[0]} .column .{category} .span-line-break") # css selector can be used

        for e in res:
            e_txt = e.get_text()

            # check if the date was supplied with year included
            # this is how mijnafvalwijzer seems to publish the dates in December)
            if (e_txt[-4:].isnumeric()): 
                date = self.parse_date(e_txt)
            else:
                date = self.parse_date(e_txt + " " + str(month_year[1]))
            self.collection_dates.append((category, date))




    def publish_to_telegram(self, collection_date: tuple[str, datetime]):
        tomorrow = datetime.today().date() + timedelta(days=1)
    
        # below is for test only
        # tomorrow = date(2021, 11, 15) + relativedelta.relativedelta(days=1) 

        if  tomorrow == collection_date[1]:
            msg = f"*__Tomorrow__*, {tomorrow.strftime('%A, %d %B')}, is *__{collection_date[0]} bin collection__* day\."
            msg_for_log = msg.replace("*","").replace("__","").replace("\\","")  #remove markdown formatting characters
            # print(msg_for_log)
            logging.info(msg_for_log)
            telegram_send.send(messages=[msg], conf=TELEGRAM_CONF, parse_mode="MarkdownV2")
        else:
            logging.info("No collection date reminder on Telegram needeed.")



    def publish_to_mqtt(self):
        paho_publisher.multiple(self.mqtt_msgs, 
                                hostname=MQTT_SERVER, 
                                port=MQTT_SERVER_PORT, 
                                client_id="avfalwijzer_publisher")
        logging.info(f"Published the upcomming collection dates to mqtt broker {MQTT_SERVER}")


    def run(self):
        logging.info("Garbage bins collection dates check initiated...")

        now = datetime.now()
        current_month_str = now.strftime('%B-%Y').lower()

        # as app will run daily, get also next month to cover edge case of run on last day of the month
        next_month = now + relativedelta.relativedelta(months=1)
        next_month_str = next_month.strftime('%B-%Y').lower()

        months = [(current_month_str, now.year), (next_month_str, next_month.year)]

        response = requests.get(URL, timeout=60)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser')

        # seek in the web page the dates for current and next month, for each trash-bin category 
        [self.parse_webpage(soup, m, c) for m in months for c in CATEGORIES]

        # a page without any date for our categories is an error page or a changed layout, not "no pickups planned":
        # stop here, so the last published dates are kept
        if not any(soup.select(f".column .{c} .span-line-break") for c in CATEGORIES):
            raise RuntimeError("No collection dates found on the page at all.")

        # get the next collection date per category
        for cat in CATEGORIES:
            next_date = next((d for d in self.collection_dates if cat in d[0] and datetime.today().date() < d[1]), None)

            # normal in December: the calendar for next year is not online yet. Clear the old date of this bin only.
            if next_date is None:
                logging.info(f"No upcoming {cat} collection date on the page.")
                if self.pub2mqtt:
                    self.mqtt_msgs.append({"topic":f"{MQTT_TOPIC}/{cat}", "payload":NO_DATE})
                continue

            logging.info(f"Next {cat} collection date: {next_date[1].strftime('%d-%B-%Y')}.")

            try:
                self.publish_to_telegram(next_date)
            except Exception:
                logging.info(f"Telegram reminder for {cat} failed.", exc_info=True)

            if self.pub2mqtt:
                self.mqtt_msgs.append({"topic":f"{MQTT_TOPIC}/{cat}", "payload":next_date[1].strftime('%A, %d %b')})
        
        if self.pub2mqtt:
            self.publish_to_mqtt()


if __name__ == '__main__':
    try:

        parser = argparse.ArgumentParser()
        parser.add_argument('--pub2mqtt', action="store_true") # True if script run with -- pub2mqtt option, False otherwise
        args = parser.parse_args()

        afvalwijzer = Afvalwijzer(args.pub2mqtt)
        afvalwijzer.run()

        logging.info("Finished!")
    except Exception:
        logging.info("Exception occured during execution.", exc_info=True)

