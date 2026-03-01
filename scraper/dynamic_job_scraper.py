# scraper/dynamic_job_scraper.py
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
import time
import pandas as pd
from typing import List, Dict

class DynamicJobScraper:
    def __init__(self, headless=True):
        """Initialize the scraper with Chrome options"""
        options = webdriver.ChromeOptions()
        if headless:
            options.add_argument('--headless')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
        options.add_argument('--disable-blink-features=AutomationControlled')
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option('useAutomationExtension', False)
        
        self.driver = webdriver.Chrome(
            service=Service(ChromeDriverManager().install()),
            options=options
        )
        self.wait = WebDriverWait(self.driver, 10)
        
    def search_jobs(self, keyword: str, location: str = "", max_pages: int = 3) -> List[Dict]:
        """Search for jobs and extract data"""
        base_url = "https://www.arbeitsagentur.de/jobsuche"
        self.driver.get(base_url)
        time.sleep(3)
        
        # Accept cookies if needed
        try:
            cookie_accept = self.driver.find_element(By.XPATH, "//button[contains(text(), 'Alle akzeptieren')]")
            cookie_accept.click()
            time.sleep(1)
        except:
            pass
        
        # Fill search form
        try:
            # Find and fill keyword field
            keyword_input = self.wait.until(
                EC.presence_of_element_located((By.ID, "keyword"))
            )
            keyword_input.clear()
            keyword_input.send_keys(keyword)
            
            # Fill location if provided
            if location:
                location_input = self.driver.find_element(By.ID, "location")
                location_input.clear()
                location_input.send_keys(location)
            
            # Click search button
            search_btn = self.driver.find_element(By.XPATH, "//button[@type='submit']")
            search_btn.click()
            time.sleep(5)
            
        except Exception as e:
            print(f"Error filling form: {e}")
            return []
        
        # Scrape multiple pages
        all_jobs = []
        for page in range(max_pages):
            print(f"Scraping page {page + 1}...")
            jobs = self.extract_jobs_from_page()
            all_jobs.extend(jobs)
            
            # Try to go to next page
            if page < max_pages - 1:
                try:
                    next_btn = self.driver.find_element(By.XPATH, "//a[@aria-label='Nächste Seite']")
                    next_btn.click()
                    time.sleep(3)
                except:
                    print("No more pages")
                    break
        
        return all_jobs
    
    def extract_jobs_from_page(self) -> List[Dict]:
        """Extract job listings from current page"""
        jobs = []
        
        # Wait for job cards to load
        try:
            job_cards = self.wait.until(
                EC.presence_of_all_elements_located((By.CSS_SELECTOR, "div.job-card, article.result"))
            )
        except:
            print("No job cards found")
            return []
        
        for card in job_cards:
            try:
                # Extract job title
                title_elem = card.find_element(By.CSS_SELECTOR, "h2, h3, .title")
                title = title_elem.text.strip()
                
                # Extract company
                try:
                    company_elem = card.find_element(By.CSS_SELECTOR, ".company, .arbeitgeber")
                    company = company_elem.text.strip()
                except:
                    company = "N/A"
                
                # Extract location
                try:
                    location_elem = card.find_element(By.CSS_SELECTOR, ".location, .ort")
                    location = location_elem.text.strip()
                except:
                    location = "N/A"
                
                # Get job link for detail page
                try:
                    link_elem = card.find_element(By.CSS_SELECTOR, "a")
                    job_url = link_elem.get_attribute("href")
                except:
                    job_url = None
                
                job_data = {
                    'title': title,
                    'company': company,
                    'location': location,
                    'url': job_url,
                    'scraped_at': time.strftime('%Y-%m-%d %H:%M:%S')
                }
                
                # If we have a URL, try to get email from detail page
                if job_url:
                    email = self.extract_email_from_detail(job_url)
                    job_data['email'] = email
                
                jobs.append(job_data)
                
            except Exception as e:
                print(f"Error extracting job: {e}")
                continue
        
        return jobs
    
    def extract_email_from_detail(self, url: str) -> str:
        """Visit job detail page to extract email if available"""
        try:
            # Open in new tab to preserve current page
            original_window = self.driver.current_window_handle
            self.driver.execute_script("window.open('');")
            self.driver.switch_to.window(self.driver.window_handles[1])
            
            self.driver.get(url)
            time.sleep(2)
            
            # Look for email in page text
            page_text = self.driver.find_element(By.TAG_NAME, "body").text
            
            # Simple email regex pattern
            import re
            email_pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'
            emails = re.findall(email_pattern, page_text)
            
            # Close tab and switch back
            self.driver.close()
            self.driver.switch_to.window(original_window)
            
            return emails[0] if emails else "No email found"
            
        except Exception as e:
            print(f"Error extracting email from detail: {e}")
            # Make sure to switch back
            if len(self.driver.window_handles) > 1:
                self.driver.close()
                self.driver.switch_to.window(self.driver.window_handles[0])
            return "Error extracting"
    
    def close(self):
        """Close the browser"""
        self.driver.quit()