# coding: utf-8

import json
import logging

import ckan.model as model
import ckan.plugins as p
import requests
from ckan.logic import get_action
from rdflib import Graph

from ckanext.dcat.harvesters.rdf import DCATRDFHarvester
from ckanext.dcat.interfaces import IDCATRDFHarvester
from ckanext.dcat.processors import RDFParserException
from ckanext.stadtzh_losdharvest.processors import LosdParser, LosdViewsParser

log = logging.getLogger(__name__)


class StadtzhLosdHarvester(DCATRDFHarvester):
    """
    LOSD harvester for the City of Zürich
    """

    p.implements(IDCATRDFHarvester, inherit=True)

    harvest_job = None

    def info(self):
        return {
            "name": "stadtzh_losdharvest",
            "title": "LOSD Harvester for the City of Zurich",
            "description": "Harvester for the LOSD Portal of the City of Zurich",
        }

    def validate_config(self, source_config):
        source_config_obj = json.loads(source_config)

        if "rdf_format" not in source_config_obj:
            source_config_obj["rdf_format"] = "text/turtle"
            source_config = json.dumps(source_config_obj)

        return super(StadtzhLosdHarvester, self).validate_config(source_config)

    def update_session(self, session):
        session.headers.update({"Accept": "text/turtle"})
        return session

    def after_create(self, harvest_object, dataset_dict, temp_dict):
        log.debug("In StadtzhLosdHarvester after_create")
        self._touch_resources(dataset_dict)

    def after_update(self, harvest_object, dataset_dict, temp_dict):
        log.debug("In StadtzhLosdHarvester after_update")
        self._touch_resources(dataset_dict)

    # submit resources to xloader
    def _touch_resources(self, dataset_dict):
        context = {
            "model": model,
            "session": model.Session,
            "user": self._get_user_name(),
            "ignore_auth": True,
        }
        dataset = get_action("package_show")(context, {"id": dataset_dict["id"]})

        for resource in dataset["resources"]:
            get_action("xloader_submit")(context, {"resource_id": resource["id"]})

    def _get_content_and_type(self, views_url, harvest_job, page=1, content_type=None):
        """
        Overwritten from parent method because our source url goes to a
        list of links to views. We need to get all those links out first,
        and then merge their independently parsed RDF graphs.
        """
        if not views_url.lower().startswith("http"):
            self._save_gather_error(
                "Could not get content for this views_url", harvest_job
            )
            return None, None

        try:
            if page > 1:
                views_url = f"{views_url}&" if "?" in views_url else f"{views_url}?"
                views_url = f"{views_url}page={page}"

            log.debug(f"Getting file {views_url}")

            session = requests.Session()
            self.update_session(session)
            r = session.get(views_url, stream=True)

            content = b""
            for chunk in r.iter_content(chunk_size=self.CHUNK_SIZE):
                content = content + chunk

            if content_type is None and r.headers.get("content-type"):
                content_type = r.headers.get("content-type").split(";", 1)[0]

        except requests.exceptions.RequestException as error:
            msg = (
                f"Could not get content from {views_url} because an error occurred. "
                f"{error}"
            )
            self._save_gather_error(msg, harvest_job)
            return None, None

        parser = LosdViewsParser()

        try:
            parser.parse(content, _format=content_type)
        except RDFParserException as e:
            self._save_gather_error(f"Error parsing the views graph: {e}", harvest_job)
            return None, None

        return self._merge_view_graphs(parser.views(), harvest_job, content_type)

    def _merge_view_graphs(self, views, harvest_job, content_type):
        results = Graph()

        for view_url in views:
            view, view_type = super(DCATRDFHarvester, self)._get_content_and_type(
                view_url, harvest_job
            )
            if view is None:
                return None, None

            # Blank node identifiers are scoped to each RDF document.
            view_parser = LosdParser()
            try:
                view_parser.parse(view, _format=view_type or content_type)
            except RDFParserException as e:
                self._save_gather_error(
                    f"Error parsing the view graph {view_url}: {e}", harvest_job
                )
                return None, None
            results += view_parser.g

        return results.serialize(format="turtle"), "text/turtle"

    def _get_guid(self, dataset_dict, source_url=None):
        """
        Overwritten from DCATRDFHarvester to return the given dataset
        name, or None if the dataset has no name.
        """
        if dataset_dict.get("name"):
            return dataset_dict["name"]

        return None

    def _read_datasets_from_db(self, guid):
        """
        Overwritten from DCATHarvester as the guid disappears from package_extras
        when the dataset is updated outside the harvesting context.
        """
        datasets = super()._read_datasets_from_db(guid)
        if not datasets:
            log.info(
                f"Checking for datasets with id=guid, as the given guid {guid} was not "
                f"found in package_extras but we might have a package with that id."
            )
            datasets = (
                model.Session.query(model.Package.id)
                .filter(model.Package.name == guid)
                .filter(model.Package.state == "active")
                .all()
            )
        return datasets
